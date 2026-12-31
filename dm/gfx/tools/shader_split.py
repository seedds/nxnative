#!/usr/bin/env python3
# All of Mario's shaders → the "package directory" dmsh_build.py understands + the shader map + the translation query answer table (thread group / shared memory of compute shaders).
# Sources (a full scan, not relying on file names): every file under RomFS (a zstd file is decompressed first, whatever its name: Mario's .zs, Paper Mario: The Thousand-Year Door's .zst; Yaz0 is decompressed, SARC is expanded member by member) and ExeFS main (NSO, lz4-decompressed), looking for
#   · BNSH ('BNSH\0\0\0\0', carried by bfsha / particle effect esetb / UI layout blarc / embedded in main):
#       +0x60 grsc block; +0x7c variation count u32; +0x80 variation table pointer (pointers are relative to the BNSH start). A variation is 0x40 bytes; the binary program is at +0x10;
#       the binary program has 6 stage pointers from +0x08: vertex, hull, domain, geometry, pixel, compute; NVN2 adds ray tracing at +0x38 and task/mesh at +0x40/+0x48. The stage code descriptor has +0x08 control pointer, +0x10 code area pointer, +0x18 code area length, +0x1c control length.
#   · BAHS (agl's sharcb: the agl / gsys resource packs, GameAglShader in the Secred pack): file header +0x1c code region start, +0x18 code region length;
#       each binary entry in the table area is 16 bytes {code offset (relative to the code region, 0x100-aligned), 0, control length 0x880 / 0x88c (3D World 0x848), signed offset of the control relative to this entry's address}.
#       Control sections are shared between programs, so pairing goes by entry, never by finding code from a control; entries are recognized by a triple check of "control magic + code magic + consistent lengths".
#   · Unity (UnityFS bundles and the serialized files under Data, read by unityfs.py): the Switch subprograms of each Shader object; the program code = a 0x60 header + one block per stage.
#       The header is 4 i32 ×6 arrays indexed by NVN stage (0 vertex 1 pixel 2 geometry 3 hull 4 domain 5 compute): [0] unused (0 or a scratch size), [1] block offset (from +0x60, -1 = no such stage), [2] control length, [3] code length;
#       Switch 2 Shader objects (platform 27) extend each array to nine slots and add a trailing word (0x94-byte header); the control and code headers identify each NVN2 stage.
#       block = control section + code area. A program's vertex / pixel stages form a pair. The game's own serialized files (data.unity3d, unity default resources) carry no type trees and borrow the bundles' Shader type tree of the same hash (second pass),
#       or take the layout unityfs.py has for that hash (KNOWN_TREES) when no bundle has one (Brain Memory Training Academy, Unity 2022.3: no bundles at all)
#       Before 2019.3 (Cuphead, Unity 2017.4; found by armyja, GitHub pull request #2) a subprogram holds one stage: program code = a 0x10 header {?, ?, control length, code length} + control section
#       + code area, and the stage is not in the code but in the Shader's m_ParsedForm (unity_stages). Its pass's pixel-input cover supplies the vertex padding pairs (unity_pass_pairs)
#       Unity 2022 (Ace Attorney Investigations Collection, 2022.3) keeps the 0x60 header in the program code, but the blob also holds parameter entries, which unity_code_blobs leaves out
#       A game's own GLSLC outputs in a TextAsset are read too (FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition, Unity 2018.4: shader.switch.vfxsb, unity_text_glslc)
#   · MSHD (MercurySteam, Metroid Dread system/shd/*.bshdat): each stage = a control section (+0x20 = control length; sometimes a small compiler option table follows) + the code area starting at the next code header;
#       NV assembly text follows the first 0x880 bytes of the control section, and SASS disassembly text follows the code area. All 478 files hold "vertex, pixel" in pairs (1, 2 or 4 pairs), paired two by two in order
#   · G2S (Koei Tecmo's KTGL, Hyrule Warriors: Age of Calamity): GLSLC compiler outputs inside the IDRK entries of the RDB data files (zlib in chunks), see idrk_shaders;
#       ROMANCE OF THE THREE KINGDOMS 8 REMAKE's newer RDB keeps them in .fdata files (a PDRK header, then IDRK entries of zlib or LZ4 chunks)
#   · SPKG (the older KTGL of Fire Emblem: Three Houses): shader packages of G2S containers, loose and inside the LINKDATA archive DATA0.bin / DATA1.bin, see kt_shaders and linkdata_jobs
#   · SDF (Capcom's RE Engine, Monster Hunter Rise): shader definitions inside the PAK archives (KPKA, entries zstd / deflate compressed), only the newest copy of each path, see kpka.py
#   · Trinity packs (Game Freak, Pokémon Legends: Z-A): BNSH inside the files of arc/data.trpfs (Oodle Mermaid, decoded by the game's own decoder in the Mac host), see trpfs_jobs and trinity_shaders
#   · SPK (Capcom's MT Framework, The Great Ace Attorney Chronicles): the shader package inside an ARC archive (zlib entries), code area + control section per shader, see mtarc_members and mtspk_shaders
#   · BEA (NintendoWare Bezel Engine archives, Big Brain Academy: Brain vs. Brain): BNSH in the .bfsha entries of the archives (zstd entries), see bea_members
#   · MGFX (MonoGame effects, Celeste, Bastion): the effects in its XNB files and SpriteBatch's in main, each shader a control section and a code area (version 5: a whole GLSLC output), see mgfx_effect
#   · dvdbnd (FromSoftware, Dark Souls Remastered): GLSLC outputs in the BND3 archives (DCX zlib entries) of the .bdt files, indexed by the .bhd5 beside each, see bhd5_entries and bdt_shaders
#   · data.arc (Super Smash Bros. Ultimate, smash_arc.py): GLSLC outputs in its SSBH shader databases and BNSH in its effects and UI layouts, each of its current files (zstd) scanned, see smash_arc_jobs
#   · PKZ (PlatinumGames, Bayonetta 3): shader objects (VSO / PSO / CSO / HSO / DSO, a control section and a code area each) in the DAT archives of the PKZ entries (Oodle Kraken, decoded by the
#       game's own decoder in the Mac host), see pkz_entries, pgdat_members and pg_shader
#   · CRA (Camelot, Mario Tennis Fever): BNSH in the FSHA, VFXB and SARC members of the NARC containers in rom:/42, its files scrambled and listed only in the NRO the game decodes at run time, see cra.py and cra_jobs
#   · HSPK (Sega Fenrir, Valkyria Chronicles 4): gzip-compressed BNSH in NSGZ records of the HSG shader package and main, see nsgz_shaders
#   · CPK (CRI's file system, Bayonetta 2): BNSH files ('.vso' / '.pso') in the PlatinumGames DAT archives of the CPK entries (CRILAYLA entries, cpk.py), see cpk_jobs
#       NieR:Automata's DAT members instead prefix length-delimited NVN code and control sections with a binding table (pg_sized_shader)
#   · HNSHV002 (Needle, Persona 5 Royal): NVN section descriptors in the shader containers embedded in main and the GSC files of its CPK archives, see needle_shaders
#   · GFPAK (Game Freak, Pokémon Sword, Pokémon Legends: Arceus): BNSH entries of the archives under bin/archive (Sword's LZ4; Arceus's Oodle Kraken, decoded by the game's own decoder in the Mac host), see gfpak_members
#   · .tfxo (Silicon Studio's YEBIS post effects, Pokémon Sword): control sections each followed by its code area, in a zlib stream in main, see tfxo_streams and tfxo_shaders
#   · Diablo III's packages (Diablo III: Eternal Collection's .cpk files, not CRI's): control sections each followed by its code area in the zlib streams of the game's SNO assets, see d3cpk.py and d3cpk_shaders
#   · CASC (Blizzard's storage, Diablo II: Resurrected's data/*.data with text manifests, casc.py): every current file decoded and scanned; its shaders are SHAD containers of BTCD records, see casc_jobs and shad_shaders
#   · control sections loose in main, in no GLSLC output or BNSH file (Advance Wars 1+2: Re-Boot Camp's Bink 2 shaders): paired with their code areas by data records or adjacency, see raw_shaders
#   · TT Games CC4 DAT archives (Skywalker Saga): indexed .nnx_shaders members, OODL chunks decoded by the game's own Oodle, with adjacent control/code pairs (ttdat.py)
#   · TT Games / Double Eleven .DATNX archives (LEGO Harry Potter Collection): hash-indexed raw or LZHAM (zlib-wrapped, 32 KiB dict) members probed with ttdat_programs (datnx.py, lzham.py)
#   · SNVN (Retro Studios, Donkey Kong Country: Tropical Freeze, Metroid Prime Remastered): zlib program records in the SNVN chunks of MaterialArchive.arc, of the MTRL resources in its
#       .pak archives and of the startup material archive LZSS-compressed in main, see rfrm_shaders and retro_main_forms
#   · BERG (Snowdrop): shader objects in compressed records of SDF data slices, see snowdrop_shaders
#   · REDengine 3 (The Witcher 3): GLSLC outputs in RDHS and FZLC caches, NVN2 stages in RDHS version 5; REDengine 4: NVN2 stages in RDHS versions 8 and 10
#   · shadercache.nx (Blind Squirrel's Unreal Engine 3 ports: BioShock Remastered v13, BioShock 2 Remastered v28): header {u32 version, u32 block count}, then per block
#       {u32 stored length, [u32 raw length in v28,] one zlib stream}; the blocks are joined before scanning because records straddle block boundaries. A record = 16-byte header
#       {u32 control length, u32 code length, ?, ?}, code area, control section; see shadercache_nx
#   · bnd2 (Criterion's Bundle 2: Need for Speed: Hot Pursuit Remastered's SHADERS.BNDL, Burnout Paradise Remastered's bundles): whole GLSLC outputs in its zlib resources, see bnd2_resources and bnd2_shaders
#   · Heaps (Dead Cells): whole GLSLC outputs in base64 after the GLSL of the engine's shader cache (shaders.cache.nx), inside its PAK archive, see heaps_pak_files and heaps_shaders
#   · Godot Switch port (Brotato): NVN stages in LZO1X-compressed HVP effects (.zfx), see hvp_shaders
#   · W4 Games' Godot 4 port: Zstandard-wrapped GLSLC outputs in the PCK's .nvn.cache members, see godot_pck_shaders
#   · Frostbite (EA SPORTS FC 27): the CompiledBytecode resources of the bundles its superbundle tables (.toc) list, in its cas files (Oodle Leviathan, decoded by the game's own decoder in the
#       Mac host), each a VNVN or 2NVN record with one code area and control section (frostbite.py), see frostbite_jobs and frostbite_shaders
#   · IDCL v12 (id Tech 6, Wolfenstein II): GLSLC outputs in indexed renderProgResource members, Oodle Kraken decoded by the game's own decoder in the Mac host; see idcl_jobs
#   · RES v5 (id Tech 6, DOOM): GLSLC in Deflate-compressed .sb members, with the current .pindex pointing into the numbered .patch files; see idtech_res_jobs
#   · PDAT (the engine with the namespace phx, Kirby Air Riders): flatbuffer records tagged PMAP, zstd frames in the .dat archives, each holding a program's control sections and code areas, see pdat_jobs and pdat_shaders
#   · Liquid Engine (Frostpunk): single NVN stages in indexed .dat archives, see liquid_shaders
#   · Unreal Engine 3 (Batman: Arkham Knight): shader records in its global shader cache (BMSG) and in the packages (the combined shader cache), whose compressed chunks are Oodle blocks decoded by the game's own decoder in the Mac host, see ue3_body and ue3_shaders
#   · CIVBSF (Firaxis, Civilization VI / VII): indexed NVBC / GLSLC or code/control payloads, see civbsf_shaders
#   · Anvil / Scimitar forges (Ubisoft, forge.py): version 28 (Immortals Fenyx Rising, 'GPUCODEONLY' records in Oodle containers and loose ShaderDataNVN.bin), versions 25 / 31 (Assassin's
#     Creed: The Ezio Collection, control sections followed by code areas in Oodle blocks), and version 27 (Assassin's Creed III Remastered, BNSH in LZO1X blocks), see forge_jobs and forge_shaders
#   · IPK (Ubisoft's UbiArt, Rayman Legends: Definitive Edition v7, Just Dance 2022 v5): whole GLSLC outputs in the .fxb effect files of bundle_*.ipk (zlib entries), see ipk_shaders
#   · Diesel (PAYDAY 2): BNSH programs in zlib-compressed shader resources indexed by bundle_db.blb and stream headers, see diesel_bundle.py
#   · APF (Vector Unit, Beach Buggy Racing 2: Island Adventure): whole GLSLC outputs in the VuShaderAsset entries (LZ4 blocks) of Assets.apf, see apf_entries and apf_shaders
#   · simp (Thekla, Order of the Sinking Star): whole GLSLC outputs in the LZ4-compressed .shader entries of data/shaders.package, see simp_entries and simp_shaders
#   · Falcom .pkg / .pka (Trails into Reverie): headerless .pkg tables (LZ4 block or zstd entries) and deduplicated .pka archives (0x7ff7cf0d) holding BNSH or Phyre RYHP GLSLC effects, see falcom_pkg, falcom_pka_jobs
#   · Shift / Marvelous .pkh / .pk (GOD EATER 3): big-endian PKH\0 index paired with a .pk blob of zlib-compressed or stored entries holding KPKy containers of BNSH shaders, see shift_pkh_jobs
#   · NXSD (TETRIS THE GRAND MASTER 4): descriptor-referenced NVN control sections and code areas, one stage per entry; see nxsd_shaders
#   · HBH1 (Level-5): a single NVN stage in an NXGL block, inside CRI CPK archives or loose; see hbh1_shader
#   · NNDXDHSC (Level-5): a single NVN or NVN2 stage (.vsb/.fsb/.gsb/.esb/.csb) with 0x80-byte header, inside CRI CPK archives or loose; see nndxdhsc_shader
#   · VFS3 (Level-5): GLSLC outputs in the shader assets of indexed archives with zstd block bodies; see vfs3.py
#   · MVGL / NXSH (Media.Vision, Digimon Story Time Stranger): MDB1 archives (wide 64-bit LZ4 or legacy 32-bit doboz, mvgl.py) whose .shad entries and embedded main records are NXVS / NXFS / NXCS containers with control and code spans; see mvgl_jobs and nxsh_shader
#   · VFS2 (Cornfox & Bros., Oceanhorn: Monster of Uncharted Seas): indexed archives (directory table, file table, optional name table) holding GLSLC outputs stored raw, bitwise-inverted, or length-prefixed zlib; see vfs2_shaders
#   · SHADERS\0 (DrinkBox Studios, Guacamelee! STCE / Guacamelee! 2): indexed whole-file shader container (shaders.dat.nx) with string table, uniform descriptors, per-shader {header, uniforms, code area, control section} blobs and trailing 29-byte entry table; see dbx_shaders
#   · BSA (Bethesda's Creation Engine, Skyrim): .fxp packs with separate vertex, pixel and compute records, each holding NVN control and code sections; see bsa_shaders
#   · PPKG (Kylotonn's KT Engine, WRC Generations): LZ4-compressed .PFX effects containing NVN code areas followed by their control sections; see ppkg_shaders
#   · PARC (Yakuza Kiwami): GLSLC outputs in SLLZ-compressed effects and stages, see parc.py
#   · BPAK (Jade, Beyond Good & Evil - 20th Anniversary Edition): LZ4-compressed .sbc records with separate NVN stages; see bpak_shaders
#   · BL (Tactics Ogre: Reborn): a scrambled ZIP member in Data/Shaders/Shader.dat holds an ARC with GLSLC outputs, see bl_shader_archive
#   · Kha / Kinc (CrossCode): Haxe Unserializer Bytes strings (s<len>:<haxe-base64>) in main, each decoding to {u32 control_len, control, u32 code_len, code, reflection}, see kha_shaders
#   · CPCK (CryEngine, Crysis 2 / 3 Remastered): shader cache files (.fxcb) inside backslash-named .pak zip archives, v10 tail directory, Okumura space-filled LZSS, bare GLSLC code + control records, see local_zip_member and cpck_shaders
#   · YCD v8 (Yacht Club Games, Mina the Hollower): separate NVN stages in .pak.yc archives, see ycd_shaders
#   · KPKl / bKPK (Kaiko / Keen PakFileDevice, Darksiders Warmastered Edition): block-compressed (aPLib) archives in main or RomFS holding BNSH shaders, see keen_pak_shaders
# Code area: 0x30 header + (graphics) 0x50 SPH + instructions; header magic 0x12345678 for graphics, 0x12345679 for compute. The control section starts with 0x98761234, +0x704 = code area length,
#   +0x700 = start of the c1 constant segment within the code area; for compute +0x748 thread group xyz (u32 ×3), +0x754 shared memory bytes (checked one by one against PC reflection on D2R's 22 compute shaders).
# Stage: BNSH uses the stage slot; BAHS uses bits 10..13 of SPH word 0 (1 vertex 2 hull 3 domain 4 geometry 5 pixel), and a compute header means compute.
# Key = sha256(first 0x880 bytes of the control section (its own length when control +0x20 says it is shorter, see ctl_len) + code area)[:16], the same as the host's prog_get: in this game many shaders share a control section but differ in code
#   (SecredUber's 16600 stage shaders have only 3079 distinct control sections, with 6367 cases of same control, different code), so hashing the control alone picks the wrong library.
# Output: <package dir>/<stage>_<source group>.bin, each record = 'BTCDBTCD' + header (+0x08 the key's 8 bytes, +0x28 control length, +0x2c code length) padded to 0x38 + code area + control section, one copy per key
#   (dmsh_build.py finds a map row's record by that key, not by the row's index: a package from another split than the map stops it instead of translating a neighbour's bytes, issue #1841);
#   map rows have the same columns as D2R's shader_map.tsv (column 5 names the source chosen for the key); the answer table has one row per compute shader {"local", "shared"} (shared memory rounded up to 16 bytes, as D2R did).
# Usage: shader_split.py <RomFS dir> <ExeFS main> <output package dir> <output map> <output answer table> [<output pair table> (geo_pairs.tsv and mesh_pairs.tsv are written beside it) [<output pipeline pair table (pso_pairs.tsv)> [<DLC RomFS dirs, comma-separated> [<play capture file list, JSON>]]]]   Environment J=concurrency (default 8)
#   With an update: give RomFS and main as comma-separated lists (base game first, e.g. data/v0/RomFS,data/v327680/RomFS); the output is the union of both versions (see main())
#   Prefix the arguments with --json-paths to pass the RomFS, main and DLC path lists as JSON arrays, including paths that contain commas.
#   Unity type trees need Unity's common string table, which is taken from the first main
# Pair table: (vertex key, pixel key) of every BNSH variation (every Unity program); dmsh_build uses it to give vertex shaders the outputs their pixel shaders read but they do not write (see dmsh_build.py vs_pad)
import base64, collections, concurrent.futures as cf, ctypes, functools, glob, hashlib, io, json, lzma, os, posixpath, re, shutil, struct, subprocess, sys, time, zlib
from contextlib import ExitStack, suppress
from multiprocessing.util import Finalize
from typing import NoReturn
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../../tools'))
from decomp import LZ4_MAX_RATIO, ZSTD_MAGIC, lz4_block, sarc_zs_dicts, zs_dict_id, zstd_block
from romfs import os, open, is_image, reuse_descriptors
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../games')); import game as _game
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import uepak, visual_concepts
from halley_pack import MAGIC as HALLEY_PACK, shader_members as halley_shader_members
import diesel_bundle
from vfs3 import HEADER as VFS3, shader_members as vfs3_shader_members
from shader_binary import (CS_MAGIC, CTL_MAGIC, GFX_MAGIC, NVN2_KEY_CTL, UE3_TAG, check, ctl_len, field,
                           nvn2_ctl, nvn2_stage, red, span, sph_stage, ue3_chunk_start, ue3_package, zstd_mod)

GAME = _game.load()   # the current game profile (DM_GAME, required): source group rules and the table header note
GROUPS, NOTE = GAME.pairs('shader_groups'), GAME.get('shader_note')
KEY_SKIP = tuple(int(x, 0) for x in GAME.get('shader_key_skip', '0+0').split('+'))   # control bytes the keys hash as zeros (key_ctl); dm/games/game.py checks the form
# The sources are what the game files hold, with no profile switch: GLSLC outputs in main (glslc_shaders), the outputs the game compiles at run time when a capture is there (DM_GLSLC_CAPTURE,
# hle_glslc.c), the shader code archives of Unreal paks once decoded on the Mac (uepak.py, DM_OODLE_JOB, hle_oodle.c); the NSP script decides from the files which of the last two to make

STAGES = ['vs', 'hs', 'ds', 'gs', 'ps', 'cs']
STAGE_NAME = {'vs': 'vertex', 'hs': 'hull', 'ds': 'domain', 'gs': 'geometry', 'ps': 'pixel', 'cs': 'compute', 'ts': 'task', 'ms': 'mesh', 'rt': 'raytracing'}   # shader_map.tsv column 3

def key_ctl(ctl):
    """The control bytes in the key: ctl_len of them, with the profile's shader_key_skip range as zeros (the host's keys_hash does the same). Batman: Arkham Knight's engine shares one control section
    among shaders whose sections differ only in GLSLC's compile information (+0x778..+0x791, +0x7d0..+0x7e7; its shader_key_skip 0x770+0x78): masked, its 24,721 sections are 5,615"""
    c = ctl[:ctl_len(ctl)]
    if nvn2_ctl(ctl): return c[:0x30] + bytes(4) + c[0x34:]
    return c[:KEY_SKIP[0]] + bytes(KEY_SKIP[1]) + c[KEY_SKIP[0] + KEY_SKIP[1]:] if KEY_SKIP[1] and KEY_SKIP[0] + KEY_SKIP[1] <= len(c) else c

def skey(ctl, code):
    return hashlib.sha256(key_ctl(ctl) + code).hexdigest()[:16]

SpoolRef = collections.namedtuple('SpoolRef', 'path off nctl ncode digest is_nvn2 pix_reads')
SPOOL_DIR: str | None = None
_SPOOL_FH = None
_SPOOL_PATH: str | None = None
_PIXEL_READS = None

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
    off = _SPOOL_FH.tell()
    _SPOOL_FH.write(ctl)
    _SPOOL_FH.write(code)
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

def bnsh_shaders(d, base, label):
    where = f'{label} BNSH @{base:#x}'
    if d[base + 0x60:base + 0x64] != b'grsc': red(f'{where} has no grsc block')
    nvar, pvar = field(d, '<IQ', base + 0x7c, f'{where} grsc')
    out = []
    for v in range(nvar):
        prog = field(d, '<Q', base + pvar + 0x40 * v + 0x10, f'{where} variation {v}')[0]
        if not prog: continue
        for si, st in enumerate(STAGES):
            sc = field(d, '<Q', base + prog + 8 + 8 * si, f'{where} variation {v} program')[0]
            if not sc: continue
            pctl, pcode, ncode, nctl = field(d, '<QQII', base + sc + 8, f'{where} variation {v} {st}')
            ctl, code = span(d, base + pctl, nctl, f'{where} variation {v} {st} control section'), span(d, base + pcode, ncode, f'{where} variation {v} {st} code area')
            why = check(label, st, ctl, code)
            if why: red(f'{label} BNSH @{base:#x} variation {v} {st}: {why}')
            out.append((f'{label}#BNSH@{base:#x}#var{v}', st, ctl, code))
        # Older programs end at +0x38. Only a pointer whose control header
        # actually identifies NVN2 stage8 admits this optional RT descriptor;
        # after that identification, malformed lengths/metadata are errors.
        if base + prog + 0x40 <= len(d):
            sc = struct.unpack_from('<Q', d, base + prog + 0x38)[0]
            if sc and base + sc + 0x20 <= len(d):
                pctl, pcode, ncode, nctl = struct.unpack_from('<QQII', d, base + sc + 8)
                prefix = d[base + pctl:base + pctl + 0x57]
                if nvn2_ctl(prefix) and len(prefix) == 0x57 and prefix[0x56] == 8:
                    ctl = span(d, base + pctl, nctl, f'{where} variation {v} rt control section')
                    code = span(d, base + pcode, ncode, f'{where} variation {v} rt code area')
                    why = check(label, 'rt', ctl, code)
                    if why: red(f'{where} variation {v} rt: {why}')
                    out.append((f'{label}#BNSH@{base:#x}#var{v}', 'rt', ctl, code))
        # NVN2's task and mesh stages follow, at +0x40 and +0x48 of the program (Ocarina of Time's foliage and models: Shader/Foliage*.bfsha, Model*.bfsha, drawn by DrawMeshTasksIndirect). An older BNSH's
        # program ends before them, so only a pointer to a control section of that stage counts
        for off, st, stage in ((0x40, 'ts', 6), (0x48, 'ms', 7)):
            if base + prog + off + 8 > len(d): continue
            sc = struct.unpack_from('<Q', d, base + prog + off)[0]
            if not sc or base + sc + 0x20 > len(d): continue
            pctl, pcode, ncode, nctl = struct.unpack_from('<QQII', d, base + sc + 8)
            if not 0x48 <= nctl < 0x10000 or base + pctl + nctl > len(d) or base + pcode + ncode > len(d): continue
            ctl, code = d[base + pctl:base + pctl + nctl], d[base + pcode:base + pcode + ncode]
            if not nvn2_ctl(ctl) or len(ctl) <= 0x56 or ctl[0x56] != stage: continue
            why = check(label, st, ctl, code)
            if why: red(f'{label} BNSH @{base:#x} variation {v} {st}: {why}')
            out.append((f'{label}#BNSH@{base:#x}#var{v}', st, ctl, code))
    return out

def shn_shaders(d, label):
    """Shin'en's SHN! resources: three {offset, stored length, length} triples at +4, +0x18 and +0x24 name metadata, relocations and GPU data, raw or LZ4 blocks when lengths differ.
    SHDROUNC objects in the metadata (loose shaders and SCENOUNC models) have a variant count at +0xc and an absolute metadata offset at +0x30 to nine 0x50-byte stage records per
    variant: {u64 GPU offset, u64 control offset}, then code/control lengths at +0x40. Relocations are for the game's CPU pointers; these offsets are read before relocation.
    Verified against Fast Fusion's loose shaders, embedded scene programs and the control keys and GPU bytes captured at startup (see the game's note).
    Decode GPU data only after finding shader objects: texture resources use the same wrapper but their large pixel payloads hold no shaders."""
    span(d, 0, 0x44, f'{label} SHN! header')
    def block(at):
        off, stored, size = field(d, '<III', at, f'{label} SHN! block')
        if stored and off < 0x44: red(f'{label} SHN! block at {at:#x}: data overlaps the header')
        raw = span(d, off, stored, f'{label} SHN! block at {at:#x}')
        if stored == size: return raw
        try: return lz4_block(raw, size)
        except ValueError as e: red(f'{label} SHN! block at {at:#x}: {e}')
    meta = block(4)
    objects = [m.start() for m in re.finditer(b'SHDROUNC', meta)]
    if not objects: return []
    data, out = block(0x24), []
    for h in objects:
        count = field(meta, '<I', h + 0xc, f'{label} SHDROUNC header')[0]
        table = field(meta, '<Q', h + 0x30, f'{label} SHDROUNC header')[0]
        span(meta, table, count * 9 * 0x50, f'{label} SHDROUNC stage table')
        for v in range(count):
            for slot in range(9):
                r = table + (v * 9 + slot) * 0x50
                k, c = struct.unpack_from('<QQ', meta, r)
                if not c: continue
                nk, nc = struct.unpack_from('<II', meta, r + 0x40)
                ctl = span(meta, c, nc, f'{label} SHDROUNC control section')
                code = span(data, k, nk, f'{label} SHDROUNC code area')
                if not nvn2_ctl(ctl): red(f'{label} SHDROUNC: invalid NVN2 control section at {c:#x}')
                st = nvn2_stage(ctl, code)
                why = check(label, st, ctl, code) if st else 'unknown shader stage'
                if why: red(f'{label} SHDROUNC variant {v} slot {slot}: {why}')
                out.append((f'{label}#SHN@{h:#x}#var{v}', st, ctl, code))
    return out

def nxsd_shaders(d, label):
    """NXSD v0x100, from ralph303's reader in issue #743: 24-byte descriptors reference 0x880-byte controls and variable-sized code areas in separate regions."""
    where = f'{label} NXSD'
    if len(d) < 0x40: red(f'{where}: truncated header')
    version, size, code32, _, count, ctl_bytes, code_bytes = field(d, '<7I', 4, where)
    table, ctl_start, code_start = field(d, '<3Q', 0x28, where)
    if version != 0x100: red(f'{where}: unsupported version {version:#x}')
    if size != len(d) or code32 != code_start: red(f'{where}: inconsistent file size or code offsets')
    if not count or ctl_bytes != count * 0x880: red(f'{where}: invalid control count or stride')
    if table < 0x40 or table + count * 0x18 != ctl_start: red(f'{where}: invalid descriptor table')
    if ctl_start + ctl_bytes != code_start or code_start + code_bytes != len(d): red(f'{where}: invalid control or code region')
    controls, ranges = set(), []
    for i in range(count):
        entry = f'{where} entry {i}'
        ctl_rel, _, code_rel, _, _, _ = field(d, '<6I', table + i * 0x18, entry)
        if ctl_rel % 0x880 or ctl_rel + 0x880 > ctl_bytes or ctl_rel in controls: red(f'{entry}: invalid or duplicate control offset')
        controls.add(ctl_rel)
        ctl_at = ctl_start + ctl_rel
        ncode = field(d, '<I', ctl_at + 0x704, entry)[0]
        code_end = code_rel + ncode
        if code_end > code_bytes: red(f'{entry}: code section lies outside the code region')
        ranges.append((code_rel, code_end, ctl_at))
    # Validate coverage before copying code: overlapping descriptors can reference the same bytes repeatedly.
    cursor = 0
    for start, end, _ in sorted(ranges):
        if start != cursor: red(f'{where}: code sections overlap or have gaps')
        cursor = end
    if cursor != code_bytes: red(f'{where}: code sections do not cover the code region')
    out = []
    for i, (start, end, ctl_at) in enumerate(ranges):
        entry = f'{where} entry {i}'
        ctl = span(d, ctl_at, 0x880, entry)
        code = span(d, code_start + start, end - start, entry)
        st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code) if code[:4] == GFX_MAGIC else None
        if not st: red(f'{entry}: unknown shader stage')
        if len(code) < (0x30 if st == 'cs' else 0x80): red(f'{entry}: truncated code header or SPH')
        why = check(entry, st, ctl, code)
        if why: red(f'{entry}: {why}')
        out.append((f'{label}#NXSD@{i}', st, ctl, code))
    return out

NXSH_STAGES = {b'NXVS': 'vs', b'NXFS': 'ps', b'NXCS': 'cs', b'NXGS': 'gs', b'NXHS': 'hs', b'NXDS': 'ds'}
NXSH_RE = re.compile(rb'NX[VFCGHD]S')

def nxsh_shader(d, base, label, strict=True):
    """Media.Vision's NXVS / NXFS / NXCS shader container (Digimon Story Time Stranger .shad files and main):
    magic, u32 total size, u32 reserved (0), u32 control offset, u32 control length, u32 code offset, u32 code length."""
    where = f'{label} {d[base:base + 4].decode("latin1")}@{base:#x}'
    fail = (lambda msg: red(f'{where}: {msg}')) if strict else (lambda _: None)
    if base + 0x1c > len(d): return fail('truncated header')
    magic = bytes(d[base:base + 4])
    if magic not in NXSH_STAGES: return fail('unknown shader magic')
    total, reserved, coff, clen, koff, klen = struct.unpack_from('<6I', d, base + 4)
    if strict:
        if total != len(d) - base: return fail(f'size {total:#x} does not match {len(d) - base:#x} bytes')
    elif reserved or total < 0x1c or base + total > len(d):
        return None
    if coff < 0x1c or clen < 0x24 or coff + clen > total: return fail('control section lies outside container')
    if koff < 0x1c or not klen or koff + klen > total: return fail('code area lies outside container')
    if not (coff + clen <= koff or koff + klen <= coff): return fail('control section and code area overlap')
    ctl, code = d[base + coff:base + coff + clen], d[base + koff:base + koff + klen]
    if not strict and ctl[:4] != CTL_MAGIC: return None
    st = glslc_stage(ctl, code)
    if st != NXSH_STAGES[magic]: return fail(f'stage {st!r} does not match {magic.decode()}')
    if len(code) < (0x30 if st == 'cs' else 0x80): return fail('truncated code header or SPH')
    why = check(where, st, ctl, code)
    if why: return fail(why)
    return (f'{label}#NXSH@{base:#x}', st, ctl, code)

def nxsh_embedded(d, label, offsets=None):
    """Embedded Media.Vision NXVS / NXFS / NXCS shader containers (Digimon Story Time Stranger's main holds its post-processing, present and compute shaders in this form)."""
    if offsets is None and CTL_MAGIC not in d: return []
    out, end = [], 0
    for at in ((m.start() for m in NXSH_RE.finditer(d)) if offsets is None else offsets):
        if at < end: continue
        hit = nxsh_shader(d, at, label, strict=False)
        if hit is not None:
            out.append(hit)
            end = at + struct.unpack_from('<I', d, at + 4)[0]
    return out

def bahs_shaders(d, label):
    # agl's .sharcfb shares the BAHS magic, but holds reflection and fallback data without NVN control sections.
    if label.endswith('.sharcfb') and len(d) >= 0x20 and struct.unpack_from('<I', d, 8)[0] == len(d) and CTL_MAGIC not in d:
        return []
    rsz, region = field(d, '<II', 0x18, f'{label} BAHS header')
    if region + rsz > len(d): red(f'{label} BAHS code region out of bounds')
    found = []
    for a in range(0, region - 16, 4):
        off, z, csz, rel = struct.unpack_from('<IIIi', d, a)
        nvn2 = 0x48 <= csz < 0x10000 and 0 <= a + rel and a + rel + csz <= region and nvn2_ctl(d[a + rel:a + rel + csz])
        # control length: Mario 0x880 / 0x88c, 3D World's BAHS version 9 0x848; NVN2 (Donkey Kong Bananza's agl resources) 0xd8
        if z or not (nvn2 or csz in (0x880, 0x88c) or 0x760 <= csz < 0x880) or off % 0x100: continue
        c = a + rel
        if c < 0 or c + csz > region or d[c:c + 4] != CTL_MAGIC: continue
        n = struct.unpack_from('<I', d, c + (0x44 if nvn2 else 0x704))[0]
        if off + n > rsz: continue
        code, ctl = d[region + off:region + off + n], d[c:c + csz]
        st = nvn2_stage(ctl, code) if nvn2 else 'cs' if code[:4] == CS_MAGIC else sph_stage(code) if code[:4] == GFX_MAGIC else None
        if not st or check(label, st, ctl, code): continue
        found.append((a, c, (f'{label}#BAHS@{a:#x}', st, ctl, code)))
    # A program entry never lies inside a control section. An NVN2 section's +0x38..+0x47 (instruction length, c1 start and end, code length: 0x1100, 0, 0x1100, 0x1100) reads as
    # an entry whose offset, control length and control distance are all that length: Ocarina of Time's agl_common.sharcb@0x357f0 paired compute shader 30's control with a vertex
    # shader's code, a shader the game never loads, and its SPH came to the translator as an instruction ("Ampere instruction 481 at 0x0"). Each section counts with its own
    # length (ctl_len), not the length an entry gives it, which for such a false entry covers real entries after it
    spans = {(c, c + ctl_len(s[2])) for _, c, s in found}
    candidates = [(a, s) for a, _, s in found if not any(lo <= a < hi for lo, hi in spans)]
    # A validated binary array is authoritative: descriptor-shaped words may also
    # occur after the control header, inside a record's other payload. Mario Kart
    # World 1.8.0's DrivePassShaderDefault has one at 0xa1de4, outside its 2,580
    # record entries, pairing compute control with unrelated vertex code.
    offsets = {a for a, _ in candidates}
    array = bahs_binary_records(d, region, offsets)
    if array is not None:
        records, end = array
        offsets.intersection_update(a for a, _ in records)
        bahs_variations(d, label, offsets, records, end)
    return [s for a, s in candidates if a in offsets]

def sead_prim_nvn1(d, label):
    """NVN1 primitive drawer and font programs share the four-offset header. Both controls precede the code areas."""
    if d[:4] != b'\x10\0\0\0' or d[0x10:0x14] != CTL_MAGIC or nvn2_ctl(d[0x10:0x58]): return []
    vc, pc, vk, pk = struct.unpack_from('<4I', d)
    if not (vc < pc < vk < pk < len(d)): return []
    out = []
    for stage, c, cend, k, kend in (('vs', vc, pc, vk, pk), ('ps', pc, vk, pk, len(d))):
        if cend - c < 0x760 or d[c:c + 4] != CTL_MAGIC or nvn2_ctl(d[c:c + 0x48]): return []
        nc = struct.unpack_from('<I', d, c + 0x20)[0]
        nk = struct.unpack_from('<I', d, c + 0x704)[0]
        if not (0x760 <= nc <= cend - c and 0x80 <= nk <= kend - k): return []
        ctl, code = d[c:c + nc], d[k:k + nk]
        if sph_stage(code) != stage or check(label, stage, ctl, code): return []
        out.append((f'{label}#SEADPRIM#var0', stage, ctl, code))
    return out

def sead_prim_shaders(d, label):
    """sead's primitive drawer (Ring Fit Adventure, Donkey Kong Bananza): four u32 offsets for vertex control, pixel control, vertex code and pixel code.
    NVN2 controls name their own length at +0x30 and the code length at +0x44."""
    if shaders := sead_prim_nvn1(d, label): return shaders
    if len(d) < 0x10: return []
    offs = struct.unpack_from('<4I', d)
    out = []
    for st, c, k in (('vs', offs[0], offs[2]), ('ps', offs[1], offs[3])):
        if not (0x10 <= c and c + 0x48 <= len(d) and nvn2_ctl(d[c:c + 0x48])): return []
        own = struct.unpack_from('<I', d, c + 0x30)[0]
        ctl = d[c:c + max(own, 0x48)]
        n = struct.unpack_from('<I', ctl, 0x44)[0]
        code = d[k:k + n]
        if len(code) != n or nvn2_stage(ctl, code) != st or check(label, st, ctl, code): return []
        out.append((f'{label}#SEADPRIM@{c:#x}', st, ctl, code))
    return out

def ndsr_shaders(d, label):
    """agl's NDSR pack (Lib/agl/agl_resource.*.sarc.zs agl_ndsr.pck, Donkey Kong Bananza: the dynamic super-resolution upscaler that writes the frame's output): 'NDSR', then from +0x10
    16-byte records up to a zero one: u32 control section offset, u32 (control length << 4 | type), u32 code area offset, u32 (code length / 16 << 8 | type). Records whose first word
    is an NVN2 control section are shaders (types 0 / 3 graphics, 6 compute; a vertex record is followed by its pixel record); the others (type 0xb, 0x50c) hold constant data.
    The control section's stage byte (+0x56) and its code length (+0x44) decide the stage and the code area, as for BNSH.
    The records start at +0x14 in Splatoon Raiders' pack, whose header has another word and other values (+4 0x40100, against 0x300 in Bananza's), so the start is the one whose first
    records point at control sections. Read from +0x10 the same pack gave no shader, the upscaler's draws were skipped and every 3D frame reached the window black"""
    if d[:4] != b'NDSR' or len(d) < 0x20: return []
    def records_from(o):   # how many of the first records point at an NVN2 control section
        count = min(16, (len(d) - o) // 16)
        records = struct.iter_unpack('<4I', d[o:o + 16 * count])
        return sum(1 for c, _, _, _ in records if c + 0x48 <= len(d) and nvn2_ctl(d[c:c + 0x48]))
    out = []; o = max((0x10, 0x14), key=records_from); prog = None
    while o + 16 <= len(d):
        c, cl, k, _ = struct.unpack_from('<4I', d, o)
        if not (c or cl or k or _): break
        # Entries are 8 bytes, a shader's control and code areas two of them, so data entries can shift the next shader by 8 (the second network of Ocarina of Time's NDVE file: u32 offset, u32 length << 4 | type)
        if not (c + 0x48 <= len(d) and nvn2_ctl(d[c:c + 0x48])): o += 8; continue
        o += 16
        ctl = d[c:c + max(cl >> 4, 0x48)]
        code = d[k:k + struct.unpack_from('<I', ctl, 0x44)[0]]
        st = nvn2_stage(ctl, code)
        if st is None or check(label, st, ctl, code): continue
        where = f'{label}#NDSR@{c:#x}'
        out.append((where, st, ctl, code))
        if st == 'vs': prog = where
        elif st == 'ps' and prog: BAHS_VAR[prog] = BAHS_VAR[where] = f'{label}#NDSR#{prog.rsplit("@", 1)[1]}'; prog = None
    return out

def ndve_shaders(d, label):
    """nn::ndve's movie enhancement file (Ocarina of Time's Movie/Ndve/Ndve-Nvn2-vid_seq5.dat.zs; Mario Kart 8 Deluxe Switch 2's UI/cmn/rouleau/Ndve-Nvn2-Legacy-vid_seq4.dat:
    the roulibr compute networks that upscale its movies). 'NDVE', +0x04 version (0x0ff00005), +0x08 u32 length of the first NDSR pack (0 when absent), +0x0c u32 length of the
    second NDSR pack, +0x10 u32 length of the roulibr networks, +0x14 u32 count, count 8-byte model records (a kind, a float scale), then pack 0, pack 1 (each NDSR pack's offsets
    count from its own start), then the networks: their tables (u32 count, 1, u32 table length, u32, then per shader u32 control offset, control length, code length, 0) give the
    same shaders as the control sections themselves, each naming its own length (+0x30) and its code area's (+0x44), the code area right behind it. Without both NDSR packs the
    movies' dispatches had no compute shader"""
    if len(d) < 0x18: return []
    sz0, sz1, _, cnt = struct.unpack_from('<4I', d, 8)
    p0 = 0x18 + 8 * cnt; p1 = p0 + sz0; nets = p1 + sz1
    if p0 > len(d): return []
    out = []
    if sz0: out.extend(ndsr_shaders(d[p0:p1], label))
    if sz1: out.extend(ndsr_shaders(d[p1:nets], label))
    return out + roulibr_networks(d, nets, label, 'NDVE')

def roul_shaders(d, label):
    """Rouleau movie enhancement file without the NDVE wrapper (Metroid Prime 4: Beyond Switch 2 Edition's RouleauForCinematics-Nvn2-*.dat): 'ROUL', u32 version (0x0ff00001),
    u32 NDSR pack length sz, then the NDSR pack at +0x0c..+0x0c+sz followed by roulibr compute networks."""
    if len(d) < 0x10 or d[:4] != b'ROUL': return []
    sz = struct.unpack_from('<I', d, 8)[0]
    nets = 0xc + sz
    if nets > len(d): return []
    out = ndsr_shaders(d[0xc:nets], label) if sz >= 0x20 else []
    return out + roulibr_networks(d, nets, label, 'ROUL')

def roulibr_networks(d, start, label, tag):
    """roulibr's compute networks from start on: each NVN2 control section names its own length (+0x30) and its code area's (+0x44), the code area right behind it"""
    out = []
    c = d.find(CTL_MAGIC, start)
    while c >= 0:
        if not c & 3 and c + 0x48 <= len(d) and nvn2_ctl(d[c:c + 0x48]):
            own, n = struct.unpack_from('<I', d, c + 0x30)[0], struct.unpack_from('<I', d, c + 0x44)[0]
            ctl, code = d[c:c + own], d[c + own:c + own + n]
            st = nvn2_stage(ctl, code)
            if st and len(code) == n and not check(label, st, ctl, code): out.append((f'{label}#{tag}@{c:#x}', st, ctl, code))
        c = d.find(CTL_MAGIC, c + 4)
    return out

def roulibr_table(d):
    """Whether d starts as roulibr's network file does without the NDVE wrapper (Tears of the Kingdom Switch 2 Edition's Lib/Rouleau/rouleau_resource-legacy.Nin_Ounce_NVN2.sarc.zs,
    member roulibr_nvn.dat: 7 networks of 9 or 10 shaders, then 12 more in another form): u32 count, 1, the table's length (16 + 16 count), a u32, then per shader the control section's
    offset from the table, its length and the code area's length, and 0. Every entry is checked against the control section it points at"""
    if len(d) < 0x20: return False
    cnt, one, tl, _ = struct.unpack_from('<4I', d)
    if one != 1 or not 0 < cnt <= 64 or tl != 16 + 16 * cnt or tl > len(d): return False
    for i in range(cnt):
        c, cl, kl, z = struct.unpack_from('<4I', d, 16 + 16 * i)
        if z or c & 3 or c < tl or c + 0x48 > len(d) or c + cl + kl > len(d) or not nvn2_ctl(d[c:c + 0x48]) or struct.unpack_from('<I', d, c + 0x30)[0] != cl or struct.unpack_from('<I', d, c + 0x44)[0] != kl:
            return False
    return True

BAHS_VAR = {}   # BAHS entry label → the program variation it belongs to (bahs_variations; var_pairs pairs by it)
def bahs_binary_records(d, region, taken):
    """Validated binary array: (entry-offset/kind records, array end), or None for
    an unrecognized layout. Used both to identify shaders and pair variations."""
    if not taken: return
    arr = min(taken) - 0x18
    if arr < 0x20: return
    asz, acnt = struct.unpack_from('<II', d, arr)
    end = arr + asz
    strays = max(1, len(taken) // 100)
    if not acnt or end > region or acnt < len(taken) - strays: return
    o, recs = arr + 8, []
    for _ in range(acnt):
        if o + 0x20 > end: return
        rs, kind = struct.unpack_from('<II', d, o)
        if rs < 0x20: return
        recs.append((o + 0x10, kind)); o += rs
    # Every candidate is a record's entry, apart from stray scan matches (Donkey
    # Kong Bananza's agl_common: 1,556 candidates, 1,555 records). Allow one
    # stray or up to 1 % in larger arrays. A larger disagreement leaves the layout unrecognized.
    if o != end or len(taken - {a for a, _ in recs}) > strays: return
    return recs, end

def bahs_variations(d, label, taken, recs, o):
    """The variations of an agl BAHS file's programs, for var_pairs. The table area holds a binary array (u32 byte size, u32 count, then per binary a record: u32 record size, u32 kind
    (0 vertex, 1 fragment, 3 compute), two u32, the 16-byte entry bahs_shaders reads) and right after it a program array (u32 byte size, u32 count, then per program: u32 record size,
    u32 name length, u32 stage mask, u32 index of its first binary, its name, its macros). A program's binaries run from its first index to the next program's; the n-th vertex binary
    and the n-th fragment binary in that range are one variation. Breath of the Wild: 109 of the 543 pairs drawn on a cold start in Zora's Domain came from these files, and none was in
    shader_pairs.tsv, which paired only BNSH variations. A file whose arrays do not read back gives no pairs"""
    acnt = len(recs)
    if o + 8 > len(d): return
    psz, pcnt = struct.unpack_from('<II', d, o)
    if o + psz > len(d) or not pcnt: return
    q, bases = o + 8, []
    for _ in range(pcnt):
        if q + 16 > o + psz: return
        rs, _nl, _mask, base = struct.unpack_from('<IIII', d, q)
        if rs < 16 or base > acnt or (bases and base < bases[-1]): return
        bases.append(base); q += rs
    if q != o + psz: return
    bases.append(acnt)
    for p in range(pcnt):
        seen = [0, 0]
        for i in range(bases[p], bases[p + 1]):
            a, k = recs[i]
            if k > 1: continue   # compute and the other kinds pair with nothing
            if a in taken: BAHS_VAR[f'{label}#BAHS@{a:#x}'] = f'{label}#BAHS#prog{p}#var{seen[k]}'
            seen[k] += 1

def mshd_shaders(d, label):
    out, c = [], d.find(CTL_MAGIC)
    while c >= 0:
        nctl = field(d, '<I', c + 0x20, f'{label} MSHD control section @{c:#x}')[0]
        g = d.find(GFX_MAGIC, c + nctl)
        if nctl < 0x880 or g < 0 or g - c - nctl > 0x400: red(f'{label} MSHD control section @{c:#x}: length {nctl:#x}, no code area header after it')
        ncode = struct.unpack_from('<I', d, c + 0x704)[0]
        ctl, code = d[c:c + nctl], span(d, g, ncode, f'{label} MSHD @{c:#x} code area')
        if ncode < 0x34: red(f'{label} MSHD @{c:#x}: a code area of {ncode:#x} bytes, shorter than its header')
        st = sph_stage(code)
        if st != ('vs', 'ps')[len(out) % 2]: red(f'{label} MSHD @{c:#x}: stage {len(out)} is {st}, not alternating vertex / pixel')
        why = check(label, st, ctl, code)
        if why: red(f'{label} MSHD @{c:#x} {st}: {why}')
        out.append((f'{label}#MSHD#var{len(out) // 2}', st, ctl, code))
        c = d.find(CTL_MAGIC, g + ncode)
    if len(out) % 2: red(f'{label} MSHD: {len(out)} stages, not in pairs')
    return out

DBX = b'SHADERS\0'
DBX_UNIFORM = 127   # fixed-size uniform descriptor: char name[124] + 3 binding bytes (Guacamelee! 2 main +0x62e1c / +0x67518)
DBX_ENTRY = 29      # <6IBI: name_off, entry_off, u_start, u_cnt, data_off, data_len, kind (0 vs / 1 ps), shader_id (+0x62fe4)
DBX_BLOB_HEAD = 20  # <5I: code_len, ctl_len, n_uniforms, cbuf_size, flags (+0x67448 / +0x67500)

def dbx_shaders(d, label):
    """DrinkBox's SHADERS container (Guacamelee! STCE and Guacamelee! 2 shaders.dat.nx; verified against Guacamelee! 2 main +0x62ba0 and +0x673f0):
      'SHADERS\\0' + u8 endian (1 = little-endian)
      + u32 strtab_len + strtab (NUL-terminated UTF-8 shader source names and entry names)
      + u32 uniform_count + uniform_count * 127-byte uniform descriptors
      + u32 data_len + data (16-byte-aligned shader blobs)
      + u32 shader_count + shader_count * 29-byte entries ending at EOF.
    Each blob in data is a 20-byte header {u32 code_len, u32 ctl_len, u32 n_uniforms, u32 cbuf_size, u32 flags}, n_uniforms * 127-byte uniform descriptors,
    the GPU code area (code_len bytes), and the NVN control section (ctl_len bytes, 0x838 here).
    The engine caches pipelines in a vs_count * ps_count table (main +0x63300), so its shaders are single-stage programs paired through separable_pairs."""
    where = f'{label} SHADERS'
    if len(d) < 13 or d[:8] != DBX: red(f'{where}: truncated header')
    endian, strtab_len = struct.unpack_from('<BI', d, 8)
    if endian != 1: red(f'{where}: unsupported endian flag {endian}')
    strtab = span(d, 13, strtab_len, f'{where} string table')
    pos = 13 + strtab_len
    uniform_cnt, = field(d, '<I', pos, f'{where} uniform count'); pos += 4
    uniform_bytes = uniform_cnt * DBX_UNIFORM
    if uniform_bytes > len(d) - pos:
        red(f'{where}: {uniform_cnt} uniform records ({uniform_bytes:#x} bytes at {pos:#x}) lie outside the {len(d):#x} bytes there are')
    pos += uniform_bytes
    data_len, = field(d, '<I', pos, f'{where} data length'); pos += 4
    if data_len > len(d) - pos:
        red(f'{where}: {data_len:#x} bytes of shader data at {pos:#x} lie outside the {len(d):#x} bytes there are')
    data_start = pos; pos += data_len
    shader_cnt, = field(d, '<I', pos, f'{where} entry count'); pos += 4
    table_bytes = shader_cnt * DBX_ENTRY
    if pos + table_bytes != len(d):
        red(f'{where}: {shader_cnt} entries ({table_bytes:#x} bytes at {pos:#x}) do not end at file size {len(d):#x}')

    def cstr(off, what):
        if off >= len(strtab): red(f'{what}: string offset {off:#x} lies outside the {len(strtab):#x}-byte string table')
        end = strtab.find(0, off)
        if end < 0: red(f'{what}: unterminated string at {off:#x}')
        try: text = strtab[off:end].decode('utf-8')
        except UnicodeDecodeError: red(f'{what}: string at {off:#x} is not UTF-8')
        if any(ch in text for ch in '\t\r\n'): red(f'{what}: string {text!r} contains a control character that would break the shader map')
        return text

    entries = []
    for i in range(shader_cnt):
        item = f'{where} entry {i}'
        name_off, entry_off, u_start, u_cnt, d_off, d_sz, kind, _ = struct.unpack_from('<6IBI', d, pos + i * DBX_ENTRY)
        name, entry = cstr(name_off, f'{item} name'), cstr(entry_off, f'{item} entry')
        if u_start > uniform_cnt or u_cnt > uniform_cnt - u_start:
            red(f'{item} ({name}:{entry}): uniform range [{u_start}, {u_start + u_cnt}) lies outside {uniform_cnt} uniforms')
        if kind not in (0, 1):
            red(f'{item} ({name}:{entry}): unsupported shader kind {kind}')
        if d_sz < DBX_BLOB_HEAD or d_off > data_len or d_sz > data_len - d_off:
            red(f'{item} ({name}:{entry}): blob ({d_sz:#x} bytes at {d_off:#x}) lies outside the {data_len:#x}-byte data section')
        entries.append((i, name, entry, u_cnt, d_off, d_sz, kind))

    # Validate non-overlapping blobs before copying code or control sections.
    cursor = 0
    for _, name, entry, _, d_off, d_sz, _ in sorted(entries, key=lambda e: (e[4], e[5])):
        if d_off < cursor: red(f'{where} ({name}:{entry}): shader blob at {d_off:#x} overlaps preceding blob ending at {cursor:#x}')
        cursor = d_off + d_sz

    out = []
    for i, name, entry, u_cnt, d_off, d_sz, kind in entries:
        item = f'{where} entry {i} ({name}:{entry})'
        base = data_start + d_off
        code_len, nctl, n_uni, _, _ = struct.unpack_from('<5I', d, base)
        if n_uni != u_cnt:
            red(f'{item}: blob uniform count {n_uni} does not match entry count {u_cnt}')
        code_off = DBX_BLOB_HEAD + DBX_UNIFORM * n_uni
        ctl_off = code_off + code_len
        if ctl_off + nctl != d_sz:
            red(f'{item}: blob spans ({code_off:#x} + {code_len:#x} + {nctl:#x}) do not match entry size {d_sz:#x}')
        code = d[base + code_off:base + ctl_off]
        ctl = d[base + ctl_off:base + ctl_off + nctl]
        if nvn2_ctl(ctl): red(f'{item}: unsupported NVN2 control section')
        if code[:4] != GFX_MAGIC or len(code) < 0x80:
            red(f'{item}: graphics code area ({len(code):#x} bytes) missing header or truncated SPH')
        st = sph_stage(code)
        expected = ('vs', 'ps')[kind]
        if st != expected:
            red(f'{item}: code stage {st!r} does not match entry stage {expected!r}')
        why = check(item, st, ctl, code)
        if why: red(f'{item}: {why}')
        out.append((f'{label}#SHDR#{name}:{entry}', st, ctl, code))
    return out

def noire_wad_shaders(d, label):
    """RAGE's WAD v1 (L.A. Noire's out.wad.nx): u32 member count, then 12 bytes per member (u32 unknown, offset, size). After the last member is a length-prefixed name per entry
    (u16 length, then that many bytes). Only the VFP members contain the split GLSLC arrays this reader uses."""
    count, = field(d, '<I', 4, label)
    if not count: red(f'{label}: empty WAD table')
    directory = span(d, 8, 12 * count, f'{label} directory')
    _, last_offset, last_size = struct.unpack_from('<III', directory, len(directory) - 12)
    data_start = 8 + len(directory)
    names = data_end = last_offset + last_size
    if not data_start <= last_offset <= data_end <= len(d): red(f'{label}: WAD last member or names outside archive data')
    out = []
    shader_end = data_start
    for _, offset, size in struct.iter_unpack('<III', directory):
        n, = field(d, '<H', names, f'{label} member name length')
        name = span(d, names + 2, n, f'{label} member name')
        names += 2 + n
        if not name.endswith(b'.vfp.nx'): continue
        try: member = name.decode('utf-8')
        except UnicodeDecodeError: red(f'{label}: WAD shader member name is not UTF-8: {name!r}')
        if any(c in member for c in '\t\r\n'): red(f'{label}: WAD shader member name would break the shader map: {name!r}')
        where = f'{label}/{member}'
        if offset < data_start or offset + size > data_end: red(f'{where}: WAD member outside data region')
        if offset < shader_end: red(f'{where}: overlapping or unordered WAD shader members')
        shader_end = offset + size
        out.extend(noire_vfp_shaders(d[offset:shader_end], where))
    if not out: red(f'{label}: no VFP shader records')
    return out

def noire_vfp_shaders(d, label):
    """VFP stores GLSLC headers, control sections and code in three separate arrays at the end of the file."""
    _, headers_len, controls_len, code_len = field(d, '<4Q', 0, label)
    header_size = 0x120
    headers = len(d) - headers_len - controls_len - code_len
    if not headers_len or headers_len % header_size or headers < 32:
        red(f'{label}: invalid VFP array lengths')
    controls = headers + headers_len
    code = controls + controls_len
    out = []
    ctl_end = code_end = 0
    for h in range(headers, controls, header_size):
        where = f'{label}#VFP@{h:#x}'
        if d[h:h + 4] != b'\x91\x68\x86\x19': red(f'{where}: missing GLSLC header')
        ctl_offset, code_offset, code_size, ctl_size = struct.unpack_from('<4I', d, h + 0xc0)
        if ctl_offset != ctl_end or code_offset != code_end or ctl_offset + ctl_size > controls_len or not 0 < code_size <= code_len - code_offset:
            red(f'{where}: invalid VFP record spans')
        ctl_end, code_end = ctl_offset + ctl_size, code_offset + code_size
        ctl, instructions = d[controls + ctl_offset:controls + ctl_end], d[code + code_offset:code + code_end]
        stage = glslc_stage(ctl, instructions) if ctl_size >= 0x708 else None
        why = check(where, stage, ctl, instructions) if stage else 'invalid VFP shader header'
        if why: red(f'{where}: {why}')
        out.append((where, stage, ctl, instructions))
    if ctl_end != controls_len or code_end != code_len: red(f'{label}: unclaimed bytes in VFP arrays')
    return out

RENDERDRAGON_MATERIAL = struct.pack('<Q', 0x0A11DA1A)
RENDERDRAGON_GRAPHICS = re.compile(rb'[VF]SH\x05')


def renderdragon_nvn_material(d, label):
    """RenderDragon's size-prefixed bgfx v5 graphics entries with NVN payloads.

    The variable-length reflection data ends in two u32 sizes, then the NVN control and code
    sections. The stored control size includes padding that its internal size can omit.
    """
    rows = []
    end = len(RENDERDRAGON_MATERIAL)
    for match in RENDERDRAGON_GRAPHICS.finditer(d):
        start = match.start()
        if start - 4 < end:
            continue
        stop = start + struct.unpack_from('<I', d, start - 4)[0]
        section = d.find(CTL_MAGIC, start + 18, stop)
        if section < 0:
            continue
        where = f'{label} bgfx entry at {start:#x}'
        if section + 0x708 > stop or stop > len(d):
            red(f'{where}: NVN sections exceed the bgfx entry')
        nctl, ncode = struct.unpack_from('<II', d, section - 8)
        gpu = section + nctl
        if nctl < 0x708 or ncode < 0x80 or gpu + ncode != stop:
            red(f'{where}: bgfx entry size does not match the NVN sections')
        stage = 'vs' if d[start] == ord('V') else 'ps'
        ctl, code = d[section:gpu], d[gpu:stop]
        why = check(where, stage, ctl, code)
        if why or sph_stage(code) != stage:
            red(f'{where}: {why or "SPH stage does not match the bgfx tag"}')
        rows.append((where, stage, ctl, code, d[start + 4:start + 8]))
        end = stop

    # Each material variation stores its vertex and fragment entries together and shares an I/O hash.
    if len(rows) % 2:
        red(f'{label}: incomplete RenderDragon shader pair')
    found = []
    for index in range(0, len(rows), 2):
        vs, ps = rows[index:index + 2]
        if vs[1] != 'vs' or ps[1] != 'ps' or vs[4] != ps[4]:
            red(f'{vs[0]}: inconsistent RenderDragon shader pair')
        where = f'{label}#var{index // 2}'
        found.extend((where, *row[1:4]) for row in (vs, ps))
    return found


def glslc_stage(ctl, code):
    """A GLSLC output's stage, from its code area's header (graphics: the SPH's stage bits), or compute when the code has no header and the control's thread group (+0x748) is filled"""
    if nvn2_ctl(ctl): return nvn2_stage(ctl, code)
    headerless_cs = code[:4] not in (CS_MAGIC, GFX_MAGIC) and len(ctl) >= 0x754 and all(struct.unpack_from('<3I', ctl, 0x748))
    return 'cs' if code[:4] == CS_MAGIC or headerless_cs else sph_stage(code) if code[:4] == GFX_MAGIC and len(code) >= 0x34 else None


def ycd_shaders(data, label):
    """YCD v8 packs have two 16-byte descriptors per entry. Each offset is relative to its descriptor's second half."""
    index, payload, end = field(data, '<3Q', 0x28, label)
    table_size, words, stride, start = field(data, '<4I', index, label)
    table = index + 8 + start
    names = table + 2 * table_size
    if (index < 0xc0 or stride != 16 or start != 8 or table_size != words * 4 or table_size % 16
            or not names <= payload <= end == len(data)):
        red(f'{label}: invalid YCD directory')
    found = []
    for pos in range(table, names, 32):
        name_size, name_rel, size, offset = struct.unpack_from('<4xI4xII8xI', data, pos)
        name_at, at = pos + 8 + name_rel, pos + 24 + offset
        if not names <= name_at < name_at + name_size < payload or data[name_at + name_size] != 0:
            red(f'{label}: invalid YCD name at entry {pos:#x}')
        name = data[name_at:name_at + name_size]
        if not name.endswith((b'.vert.bin', b'.frag.bin')): continue
        where = f'{label}#{name.decode("utf-8")}#NVN@{at:#x}'
        if at < payload or size < 8 or at + size > end:
            red(f'{where}: invalid YCD shader range')
        cn, kn = struct.unpack_from('<2I', data, at)
        if 8 + cn + kn != size:
            red(f'{where}: inconsistent YCD shader lengths')
        ctl, code = data[at + 8:at + 8 + cn], data[at + 8 + cn:at + size]
        stage = 'vs' if name.endswith(b'.vert.bin') else 'ps'
        if glslc_stage(ctl, code) != stage:
            red(f'{where}: YCD shader stage disagrees with its name')
        if why := check(where, stage, ctl, code):
            red(f'{where}: {why}')
        found.append((where, stage, ctl, code))
    return found


def glslcobj_shaders(data, label):
    """Read the paired graphics stages from a loose .glslcobj (Monster Boy).

    The header holds a stage count, a name length including the terminator,
    and one absolute u64 offset per stage. A stage record holds four u32s
    (stage ID, code size, control size, absolute control offset), then code.
    """
    if len(data) < 24:
        red(f'{label}: truncated GLSLCOBJ header')
    count, name_size, first, second = struct.unpack_from('<IIQQ', data)
    if count != 2 or not name_size or 24 + name_size > first or not first < second < len(data):
        red(f'{label}: invalid GLSLCOBJ stage table')
    if data[24 + name_size - 1] != 0:
        red(f'{label}: unterminated GLSLCOBJ program name')

    found = []
    for start, end in ((first, second), (second, len(data))):
        code_start = start + 16
        if code_start > end:
            red(f'{label}: truncated GLSLCOBJ stage header at {start:#x}')
        stage_id, code_size, ctl_size, ctl_start = struct.unpack_from('<4I', data, start)
        code_end = code_start + code_size
        ctl_end = ctl_start + ctl_size
        if code_end > ctl_start or ctl_end > end:
            red(f'{label}: invalid GLSLCOBJ stage bounds at {start:#x}')
        code, ctl = data[code_start:code_end], data[ctl_start:ctl_end]
        stage = glslc_stage(ctl, code)
        if stage is None or {'vs': 0, 'ps': 1}.get(stage) != stage_id or any(row[1] == stage for row in found):
            red(f'{label}: invalid GLSLCOBJ stage at {start:#x}')
        if why := check(label, stage, ctl, code):
            red(f'{label}: GLSLCOBJ {stage}: {why}')
        found.append((f'{label}#var', stage, ctl, code))
    return found


HBH1 = b'HBH1'
NNDXDHSC = b'NNDXDHSC'
NNDXDHSC_STAGE = {1: 'vs', 2: 'ps', 3: 'gs', 6: 'cs'}


def nndxdhsc_shader(d, label):
    """A Level-5 stage in an NNDXDHSC file (e.g. .vsb/.fsb/.gsb/.esb/.csb): 0x80-byte header with version 1 at +0x08, stage ID at +0x0c, code {offset, size} at +0x48 and control {offset, size} at +0x50. Holds either Switch 1 NVN or Switch 2 NVN2 sections; single-stage programs paired at draw time (separable_pairs)."""
    where = f'{label} NNDXDHSC'
    if len(d) < 0x80:
        red(f'{where}: truncated header')
    version, stage_id = field(d, '<2I', 8, where)
    if version != 1:
        red(f'{where}: expected version 1, got {version}')
    code_at, code_size, ctl_at, ctl_size = field(d, '<4I', 0x48, where)
    if not (code_size and ctl_size and code_at >= 0x80 and ctl_at >= 0x80
            and code_at + code_size <= len(d) and ctl_at + ctl_size <= len(d)
            and (code_at + code_size <= ctl_at or ctl_at + ctl_size <= code_at)):
        red(f'{where}: invalid code or control range')
    code = d[code_at:code_at + code_size]
    ctl = d[ctl_at:ctl_at + ctl_size]
    stage = glslc_stage(ctl, code)
    if not stage:
        red(f'{where}: unknown shader stage')
    expected = NNDXDHSC_STAGE.get(stage_id)
    if expected is not None and expected != stage:
        red(f'{where}: header stage {stage_id} ({expected}) disagrees with {stage}')
    if stage != 'cs' and code_size < 0x80:
        red(f'{where}: truncated graphics code header')
    why = check(where, stage, ctl, code)
    if why:
        red(f'{where}: {why}')
    return f'{label}#NNDXDHSC', stage, ctl, code


def hbh1_shader(d, label):
    """A Level-5 stage in an HBH1 file. The NXGL block's offsets are relative to its own header."""
    where = f'{label} HBH1'
    start, size = field(d, '<2I', 0x24, where)
    if start < 0x40 or size < 0x20 or start + size > len(d):
        red(f'{where}: invalid NXGL block range')
    magic, version, code_at, code_size, ctl_at, ctl_size = field(d, '<4s5I', start, where)
    if magic != b'NXGL' or version != 1:
        red(f'{where}: expected NXGL version 1')
    if not (code_size and ctl_size >= 0x760 and code_at >= 0x20 and code_at + code_size <= ctl_at <= size - ctl_size):
        red(f'{where}: invalid NXGL code or control range')
    code = d[start + code_at:start + code_at + code_size]
    ctl = d[start + ctl_at:start + ctl_at + ctl_size]
    stage = glslc_stage(ctl, code)
    if not stage: red(f'{where}: unknown shader stage')
    if stage != 'cs' and code_size < 0x80: red(f'{where}: truncated graphics code header')
    why = check(where, stage, ctl, code)
    if why: red(f'{where}: {why}')
    return f'{label}#HBH1@{start:#x}', stage, ctl, code

def glslc_layout(d, h):
    """The header of the GLSLC output at h → (the whole output's length, section count, first section header, distance between section headers), all relative to the output.
    An NVN2 output (Pokemon Pokopia's G2S containers and main: GPU code version 0xc9 at +0x30, +0x44 zero) has the same section header fields as an NVN output, further along"""
    w = lambda o: struct.unpack_from('<I', d, h + o)[0]
    if h + 0x68 <= len(d) and w(0x30) == 0xc9 and not w(0x44): return w(0x5c), w(0x64), 0xa8, 0x98
    return (w(0x44), w(0x4c), 0x90, 0x90) if h + 0x50 <= len(d) else (0, 0, 0x90, 0x90)

def glslc_section(d, h, size):
    """The GPU code sections of the GLSLC output at h, from its section headers (glslc_layout): output +0x4c = section count, section i's header at +0x90 + 0x90 i = {u32 size, u32 data offset (from the
    output), u32 type (0 = GPU code)}; a GPU code header adds +0x30 control offset, +0x34 code offset (both from the section's data), +0x38 code length, +0x3c control length.
    → [(control, code)] of each GPU code section, or None"""
    _, n, first, stride = glslc_layout(d, h); secs = []
    if not 0 < n <= 1024 or h + first + stride * n > len(d): return None
    for i in range(n):
        s = h + first + stride * i
        ssz, soff, typ = struct.unpack_from('<3I', d, s)
        if typ: continue
        co, ko, kn, cn = struct.unpack_from('<4I', d, s + 0x30)
        if soff + ssz > size or co + cn > ssz or ko + kn > ssz: return None
        secs.append((d[h + soff + co:h + soff + co + cn], d[h + soff + ko:h + soff + ko + kn]))
    return secs

def glslc_program(d, h, size, label):
    """A GLSLC output of several stages, compiled together as one program (Baba Is You: each of the 120 outputs in Assets.dat holds a pixel and a vertex shader, then a reflection section): every
    GPU code section by the section headers. Its stages pair with each other (var_pairs), not as single-stage programs (separable_pairs). An NVN2 raytracing pipeline output (Indiana Jones and the
    Great Circle's renderprogdxrpipeline) packs many independent rt shader modules into one GLSLC output, each returned separately without a #var suffix. [] when a section fails the triple check or
    non-rt stages share a stage"""
    secs = glslc_section(d, h, size) or []
    sts = [glslc_stage(ctl, code) for ctl, code in secs]
    if len(secs) < 2 or any(not st or check(label, st, ctl, code) for st, (ctl, code) in zip(sts, secs)): return []
    if all(st == 'rt' for st in sts):
        return [(f'{label}#GLSLC@{h:#x}#rt{i}', 'rt', ctl, code) for i, (ctl, code) in enumerate(secs)]
    if len(set(sts)) < len(sts): return []
    return [(f'{label}#GLSLC@{h:#x}#var', st, ctl, code) for st, (ctl, code) in zip(sts, secs)]

GLSLC_MAGIC = b'\x91\x68\x86\x19'

def glslc_shaders(d, label, need=True, skip=(), ranges=None, offsets=None):
    """GLSLC compiler outputs (838 in 13 Sentinels' main read-only segment, one stage each): from the magic 0x19866891, +0x44 = the whole output's length; an output of one stage holds exactly one control section,
    read by its section header (glslc_section), else with the code area right after it (control +0x20 = control length); one of several stages is read by its section headers (glslc_program).
    The magic is only 4 bytes, so only outputs that pass the triple check are kept. Every game's main is searched: Unity's player has 11 of its own (Fire Emblem Engage, Ace Attorney Investigations
    Collection) beside the game's shaders in its bundles, KTGL and Vanillaware's engine compile theirs into main (13 Sentinels: 838), the others have none.
    need: stop when there is none (a capture file); a Koei Tecmo G2S container (idrk_shaders) or a main may hold none. ranges, when supplied, receives the byte ranges of accepted outputs.
    SDK 6's GLSLC (output version 0x1d.2, Fire Emblem: Three Houses) writes 0x848- and 0x850-byte control sections (ctl_len's lower range) and compute code with no 0x12345679 header: the instructions
    start at code +0 (the first word is a scheduling word), and the stage then comes from the control's thread group (+0x748), which only compute sections fill. Its few version-0x1d.0 outputs keep
    something else at control +0x20 (odd values such as 0x136b), so a length that is not a multiple of 4 is not a control length"""
    out = []
    def accept(h, size, programs):
        out.extend(programs)
        if programs and ranges is not None: ranges.append((h, h + size))

    if offsets is None: offsets = (m.start() for m in re.finditer(re.escape(GLSLC_MAGIC), d))
    for h in offsets:
        if any(a <= h < b for a, b in skip): continue
        if h + 0x48 > len(d): continue
        size, _, first, _ = glslc_layout(d, h)
        if first == 0xa8:   # NVN2: its section headers say everything; its control sections are too short for the rule below
            if not 0 < size <= len(d) - h: continue
            secs = glslc_section(d, h, size) or []
            if len(secs) > 1: accept(h, size, glslc_program(d, h, size, label))
            elif secs and (st := glslc_stage(*secs[0])) and not check(label, st, *secs[0]): accept(h, size, [(f'{label}#GLSLC@{h:#x}', st, *secs[0])])
            continue
        c = d.find(CTL_MAGIC, h, h + size) if 0x760 < size <= len(d) - h else -1
        if c < 0: continue
        # The output's own section header says where its control section and code area are (glslc_section), and is read first. A control section can be followed by more than
        # its +0x20 length says: SDK 21's GLSLC (Trails in the Sky 2nd Chapter's main, 1.0.4: the compute shader at main+0x7774a8) puts its NVcp5.0 assembly listing there, 0x1be48
        # bytes from control +0x878, and the code area 0x180 bytes past its +0x20 length (section header +0x34), so the rule below took 0x180 bytes before the code area. SDK 4's
        # GLSLC (output version 0x20.4, Dark Souls Remastered: 44 of main's 72 outputs and the pixel shaders in its archives) writes control sections whose +0x20 is 12 bytes short of
        # their length, the same mismatch the other way. Extra CTL magic in Team Ninja's GLSLC metadata does not add a GPU section.
        sec = glslc_section(d, h, size)
        if sec and len(sec) == 1 and (st := glslc_stage(*sec[0])) and not check(label, st, *sec[0]): accept(h, size, [(f'{label}#GLSLC@{h:#x}', st, *sec[0])]); continue
        if (sec and len(sec) > 1) or d.find(CTL_MAGIC, c + 4, h + size) >= 0:
            accept(h, size, glslc_program(d, h, size, label)); continue
        # Without a usable section header: the code area right after the control section's +0x20 length
        nctl, ncode = (struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]) if c + 0x708 <= h + size else (0, 0)   # 0: a control section the output does not hold
        ctl, code = d[c:c + nctl], d[c + nctl:c + nctl + ncode]
        st = glslc_stage(ctl, code) if nctl >= 0x760 and not nctl & 3 and c + nctl + ncode <= h + size else None
        if not st or check(label, st, ctl, code): continue
        accept(h, size, [(f'{label}#GLSLC@{h:#x}', st, ctl, code)])
    if not out and need: red(f'{label}: no GLSLC output')
    return out


def parc_shaders(data, label):
    """GSFX4 and GSFX5 share the same four offset/size pairs for one program."""
    import parc
    if not data.startswith(parc.EFFECT_MAGICS):
        return glslc_shaders(data, label)
    magic = data[:5].decode('ascii')
    if len(data) < 0x50 or struct.unpack_from('<I', data, 0x0c)[0] != len(data):
        red(f'{label}: invalid {magic} size')
    stages = {}
    end = 0x50
    for start, size in struct.iter_unpack('<II', data[0x30:0x50]):
        if not size:
            continue
        if start < end or size > len(data) - start:
            red(f'{label}: invalid {magic} stage bounds')
        end = start + size
        entries = glslc_shaders(data[start:end], f'{label}@{start:#x}')
        if len(entries) != 1 or entries[0][1] in stages:
            red(f'{label}: invalid {magic} program stages')
        _, stage, ctl, code = entries[0]
        stages[stage] = (f'{label}#GLSLC@0x0#var', stage, ctl, code)
    if not stages:
        red(f'{label}: empty {magic} program')
    return list(stages.values())


def bl_shader_archive(data, image, label):
    """BL's Shader.dat wraps one ARC in a ZIP. Undo the three-bit circular shift and the two repeating XOR tables used by the game before it inflates the member.
    The ZIP magic identifies word 8 of the first table in main. The second table follows the first, and the recovered ZIP header and member CRC verify the candidate."""
    import io, zipfile

    if len(data) < 30:
        return []
    shifted = bytes(((a << 3) & 0xff) | (b >> 5) for a, b in zip(data, data[1:] + data[:1]))
    marker = (struct.unpack_from('<I', shifted)[0] ^ int.from_bytes(ZIP, 'little')).to_bytes(4, 'little')
    for match in re.finditer(re.escape(marker), image):
        start = match.start() - 8 * 4
        if start < 0 or start % 4 or start + 32 * 4 > len(image):
            continue
        masks = struct.unpack_from('<32I', image, start)
        _, version_flags, method_time, date_crc = (word ^ masks[i + 8] for i, word in enumerate(struct.unpack_from('<4I', shifted)))
        if not 10 <= (version_flags & 0xffff) <= 63 or method_time & 0xffff not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            continue
        second_start = (date_crc >> 24) & 0x7f
        decoded = bytearray(shifted)
        for i, (word,) in enumerate(struct.iter_unpack('<I', shifted[:len(shifted) & ~3])):
            mask = masks[(8 + i) % 15]
            if i >= 4:
                mask ^= masks[15 + (second_start + i - 4) % 17]
            struct.pack_into('<I', decoded, i * 4, word ^ mask)
        try:
            with zipfile.ZipFile(io.BytesIO(decoded)) as archive:
                entries = archive.infolist()
                if len(entries) != 1 or entries[0].header_offset != 0:
                    red(f'{label}: expected one ZIP member')
                member = entries[0]
                raw = archive.read(member)
        except (ValueError, RuntimeError, zipfile.BadZipFile, zlib.error) as e:
            red(f'{label}: cannot decode BL shader archive: {e}')
        if not raw.startswith(b'ARC\0\0\1'):
            red(f'{label}#{member.filename}: expected BL ARC version 0x100')
        return glslc_shaders(raw, f'{label}#{member.filename}')
    return []

SNOWDROP_RECORD = rb'(?:[\xc5\xc6]\x00\xcd\xab|\xef\x02\xbc\xda)'
SNOWDROP_NVN2 = b'\xef\x02\xbc\xda'
SNOWDROP_TOC = b'WEST'
def snowdrop_wrapped(d, label):
    """Shader cache records can themselves be SDF zstd chunks. Peek at the decoded header of each frame, and finish only frames starting with a cache record, not other assets.
    Incremental input keeps false frame magics and a large enclosing slice from causing an unbounded copy of all trailing bytes."""
    zstd = zstd_mod()
    for m in re.finditer(re.escape(ZSTD_MAGIC), d):
        h = pos = m.start(); dec = zstd.ZstdDecompressor(); head = b''
        try:
            while len(head) < 20 and not dec.eof:
                chunk = d[pos:pos + 0x20000] if dec.needs_input else b''
                if dec.needs_input and not chunk: break
                pos += len(chunk); head += dec.decompress(chunk, 20 - len(head))
        except zstd.ZstdError: continue   # a magic inside another compressed asset
        if len(head) != 20 or not re.match(SNOWDROP_RECORD, head): continue
        parts = [head]
        try:
            while not dec.eof:
                chunk = d[pos:pos + 0x20000] if dec.needs_input else b''
                if dec.needs_input and not chunk: red(f'{label} Snowdrop chunk @{h:#x}: truncated frame')
                pos += len(chunk); parts.append(dec.decompress(chunk))
        except zstd.ZstdError as e: red(f'{label} Snowdrop chunk @{h:#x}: {e}')
        yield h, pos - len(dec.unused_data), b''.join(parts)


def snowdrop_objects(raw, where):
    """The shader objects of one decoded Snowdrop cache record: each GLSLC / NVN2 control section sits immediately before its code area."""
    out = []
    for cm in re.finditer(re.escape(CTL_MAGIC), raw):
        c = cm.start()
        if c + NVN2_KEY_CTL <= len(raw) and nvn2_ctl(raw[c:c + NVN2_KEY_CTL]):
            nc, nk = struct.unpack_from('<I', raw, c + 0x30)[0], struct.unpack_from('<I', raw, c + 0x44)[0]
            if nc < NVN2_KEY_CTL or nc & 3 or not nk or c + nc + nk > len(raw): continue
            ctl, code = raw[c:c + nc], raw[c + nc:c + nc + nk]
            st = nvn2_stage(ctl, code)
            if st and not check(where, st, ctl, code): out.append((f'{where}:{c:#x}', st, ctl, code))
            continue
        if c + 0x708 > len(raw): continue
        nc, nk = struct.unpack_from('<I', raw, c + 0x20)[0], struct.unpack_from('<I', raw, c + 0x704)[0]
        if nc < 0x760 or nc & 3 or nk < 0x34 or c + nc + nk > len(raw): continue
        ctl, code = raw[c:c + nc], raw[c + nc:c + nc + nk]
        st = glslc_stage(ctl, code)
        if st and not check(where, st, ctl, code): out.append((f'{where}:{c:#x}', st, ctl, code))
    return out


def snowdrop_sdf_toc(path, label):
    """Parse a Snowdrop v43+ WEST .sdftoc radix tree and return the .mcache entries grouped by package ID."""
    with open(path, 'rb') as f: toc = f.read()
    if len(toc) < 0x60 or toc[:4] != SNOWDROP_TOC: return {}
    ver, raw_sz, comp_sz = struct.unpack_from('<3I', toc, 4)
    if ver < 0x2b: return {}
    start = len(toc) - comp_sz - 0x30
    if start < 0x60 or toc[-0x30:-0x28] != b'massive\0' or toc[-8:] != b'ubisoft\0':
        red(f'{label}: unexpected Snowdrop WEST v{ver} TOC layout')
    try: data = zlib.decompress(toc[start:start + comp_sz])
    except zlib.error as e: red(f'{label}: corrupt Snowdrop WEST TOC stream: {e}')
    if len(data) != raw_sz: red(f'{label}: Snowdrop WEST TOC length {len(data)} != {raw_sz}')
    by_pkg = {}
    stack = [(0, '')]
    while stack:
        pos, prefix = stack.pop()
        if pos >= len(data): continue
        b = data[pos]
        if b == 0: continue
        if 1 <= b <= 0x1f:
            stack.append((pos + 1 + b, prefix + data[pos + 1:pos + 1 + b].decode('latin1')))
        elif 0x41 <= b <= 0x5a:
            v = b - 0x41; has_sfx = v > 10; nparts = (v - 11) if has_sfx else v; p = pos + 1; parts = []
            if nparts > 0:
                p += 4; dlen = data[p] & 3; p += 1
                if dlen: p += dlen + 8
                for _ in range(nparts):
                    fl = data[p]; p += 1
                    rlen = (fl & 3) + 1
                    rsize = int.from_bytes(data[p:p + rlen], 'little'); p += rlen
                    if fl & 0x20:
                        ctype = data[p]; sb_ = data[p + 1]; p += 2
                        cl1, cl2 = sb_ & 0xf, sb_ >> 4
                        csize = int.from_bytes(data[p:p + cl1], 'little') if cl1 else 0; p += cl1 + cl2
                    else:
                        ctype, csize = 0, rsize
                    streamed = (fl >> 6) & 1; olen = (fl >> 2) & 7
                    off = int.from_bytes(data[p:p + olen], 'little') if olen else 0; p += olen
                    pkg = struct.unpack_from('<H', data, p)[0]; p += 2
                    blks = ()
                    if ctype != 0 and not streamed and rsize > 0x10000:
                        nb = (rsize + 0xffff) >> 16
                        if nb > 1: blks = struct.unpack_from(f'<{nb}H', data, p); p += nb * 2
                    parts.append((pkg, off, rsize, csize, ctype, blks))
            name = prefix
            if has_sfx:
                sn = data[p]; p += 1
                name = prefix + data[p:p + sn].decode('latin1'); p += sn
            if name.endswith('.mcache'):
                for pkg, off, rsize, csize, ctype, blks in parts:
                    by_pkg.setdefault(pkg, []).append((off, rsize, csize, ctype, blks, name))
        else:
            right = struct.unpack_from('<I', data, pos + 1)[0]
            stack.append((right, prefix))
            stack.append((pos + 5, prefix))
    return by_pkg


def snowdrop_sdf_jobs(files, heads):
    """Snowdrop v43+ WEST .sdftoc archives (Star Wars Outlaws): read only indexed .mcache shader entries from sibling BERG .sdfdata slices."""
    jobs, taken = [], set()
    by_dir = {}
    for p, r in files: by_dir.setdefault(os.path.dirname(p), []).append((p, r))
    for p, r in files:
        h = heads[p]
        if not p.endswith('.sdftoc') or len(h) < 8 or h[:4] != SNOWDROP_TOC or struct.unpack_from('<I', h, 4)[0] < 0x2b:
            continue
        by_pkg = snowdrop_sdf_toc(p, '/' + r)
        if not by_pkg: continue
        taken.add(p)
        pkg_files = {}
        for sp, sr in by_dir.get(os.path.dirname(p), ()):
            if sp.endswith('.sdfdata') and heads[sp][:4] == b'BERG':
                taken.add(sp)
                m = re.match(r'^sdf-[^-]+-(\d+)', os.path.basename(sp))
                if m: pkg_files[int(m.group(1))] = (sp, sr)
        for pkg, items in sorted(by_pkg.items()):
            if pkg not in pkg_files: red(f'/{r}: missing Snowdrop SDF package {pkg} for .mcache shaders')
            sp, sr = pkg_files[pkg]
            items.sort()
            jobs.append((sp, sr, (SNOWDROP_TOC, items)))
    return jobs, taken


def snowdrop_sdf_shaders(path, rel, items, found):
    """Extract NVN2 shader objects from indexed Snowdrop v43 .mcache entries (stored or Oodle-compressed)."""
    with open(path, 'rb') as f:
        for off, rsize, csize, ctype, blks, name in items:
            where = f'/{rel}#SNOWDROP@{name}'
            f.seek(off)
            if ctype == 0:
                raw = f.read(rsize)
            elif ctype == 2:
                if blks:
                    parts, done = [], 0
                    for bsz in blks:
                        want = min(0x10000, rsize - done)
                        parts.append(f.read(want) if bsz == 0 else oodle(f.read(bsz), want))
                        done += want
                    raw = b''.join(parts)
                else:
                    raw = oodle(f.read(csize), rsize)
            else:
                red(f'{where}: unsupported Snowdrop SDF compression type {ctype}')
            if len(raw) != rsize: red(f'{where}: decoded {len(raw)} bytes, expected {rsize}')
            if raw[:4] == SNOWDROP_NVN2:
                if len(raw) < 20: red(f'{where}: truncated Snowdrop cache header')
                nraw, nstored = struct.unpack_from('<II', raw, 12)
                if not nstored or 20 + nstored > len(raw): red(f'{where}: stored bytes out of bounds')
                body = zlib.decompress(raw[20:20 + nstored])
                if len(body) != nraw: red(f'{where}: expected {nraw} raw bytes, got {len(body)}')
                found.extend(snowdrop_objects(body, where))
            else:
                found.extend(snowdrop_shaders(raw, where, wrapped=False))


SNOWDROP_CACHE = b'\xd4\x00\xcd\xab'   # 0xabcd00d4: the decoded head of a bare cache record (.mcache), then its kind, 0 and twice the length of what follows its 20-byte header
ZLIB_HEADERS = re.compile(b'|'.join(re.escape(bytes((cmf, flg))) for cmf in range(8, 0x79, 16)
                                   for flg in range(256) if not flg & 32 and (cmf * 256 + flg) % 31 == 0))


def snowdrop_zlib(d, label):
    """Older SDF data slices (South Park: The Fractured But Whole, SDF version 22) store each shader cache file (camel/shadercache/nx/*.mcache) as a bare zlib stream,
    without the 20-byte c5 / c6 record header: the data slice holds only the stream, at the offset its table of contents gives. Its decoded head is a 0xabcd00d4 record, and the shader objects
    inside have the same layout as in the c5 / c6 records. Find each stream by its zlib header (CMF / FLG check) and a peek at the first decoded bytes, then decode it in full: the
    base game's slice sdf-A-0200 holds 1,994 of them, matching the game's own _DataPartList.txt. A file over 64 KB is a run of 64 KB streams, decoded one after another up to the length in its head. A cheap peek rejects the other assets; bytes inside a decoded record are skipped by position"""
    out, mv, end = [], memoryview(d), 0
    for m in ZLIB_HEADERS.finditer(d):
        h = m.start()
        if h < end or h + 26 > len(d): continue
        dec = zlib.decompressobj()
        try: head = dec.decompress(mv[h:h + 256], 20)
        except zlib.error: continue
        if len(head) < 20 or head[:4] != SNOWDROP_CACHE or head[8:12] != bytes(4) or head[12:16] != head[16:20]: continue   # +4: the record's kind (0x13c, 0x65, ...)
        nraw = struct.unpack_from('<I', head, 12)[0] + 20   # the length after the 20-byte header
        parts, got, pos = [], 0, h
        while got < nraw:   # a file over 64 KB is stored as consecutive zlib streams of 64 KB each (the list's Block column)
            size = min(nraw - got, 0x10000)
            dec, lim = zlib.decompressobj(), min(pos + size + 0x500, len(d))
            try: part = dec.decompress(mv[pos:lim], size + 1)
            except zlib.error as e: red(f'{label} Snowdrop zlib record @{h:#x}, block @{pos:#x}: {e}')
            if len(part) != size or not dec.eof: red(f'{label} Snowdrop zlib record @{h:#x}: block @{pos:#x} did not finish at {size} raw bytes')
            parts.append(part); got += size; pos = lim - len(dec.unused_data)
        end = pos
        out += snowdrop_objects(b''.join(parts), f'{label}#SDFZLIB@{h:#x}')
    return out


SNOWDROP_LZ4_MAGIC = b'\x91\xd9\xcd\xbb'
SNOWDROP_LZ4_HEADER = struct.Struct('<4s4I')
SNOWDROP_BLOCK = 0x10000


def lz4_sequence_length(d, pos, n):
    if n == 15:
        while True:
            extra = d[pos]; pos += 1; n += extra
            if extra != 255: break
    return n, pos


def snowdrop_lz4_block(d, pos, size, *, prefix=False):
    """Decode one raw LZ4 block and return its end, or decode just enough to check a cache header."""
    out = bytearray()
    while True:
        token = d[pos]; pos += 1
        literals, pos = lz4_sequence_length(d, pos, token >> 4)
        remaining = size - len(out)
        if pos + literals > len(d) or (literals > remaining and not prefix):
            raise ValueError('literal run exceeds the block')
        out.extend(d[pos:pos + min(literals, remaining)])
        pos += literals
        if len(out) == size: return pos, bytes(out)

        distance = d[pos] | d[pos + 1] << 8; pos += 2
        if not 0 < distance <= len(out): raise ValueError('invalid match distance')
        length, pos = lz4_sequence_length(d, pos, token & 15)
        length += 4
        remaining = size - len(out)
        if length >= remaining and not prefix: raise ValueError('block ends in a match')
        length = min(length, remaining)
        start = len(out) - distance
        match = out[start:start + min(distance, length)]
        out.extend(match * (length // len(match)))
        out.extend(match[:length % len(match)])
        if len(out) == size: return pos, bytes(out)


def snowdrop_lz4_shaders(d, label):
    """SDF v23 cache files are raw LZ4 blocks of at most 64 KiB decoded, with no lengths between blocks.
    The first block puts the cache magic in its initial literal run. The decoded 20-byte header gives the full record length.
    Decode the header before trusting its size, then continue one block at a time and skip candidates inside the stored record.
    """
    out, end = [], 8
    for m in re.finditer(re.escape(SNOWDROP_LZ4_MAGIC), d):
        start = m.start() - 1
        if start < end or not 4 <= d[start] >> 4 < 15: continue
        try: _, header = snowdrop_lz4_block(d, start, SNOWDROP_LZ4_HEADER.size, prefix=True)
        except (IndexError, ValueError): continue   # a literal magic inside an unrelated asset
        magic, _, zero, body, reserved = SNOWDROP_LZ4_HEADER.unpack(header)
        if magic != SNOWDROP_LZ4_MAGIC or zero or reserved or body < 0x760: continue
        where = f'{label}#SNOWDROP@{start:#x}'
        size = body + SNOWDROP_LZ4_HEADER.size
        if size > min(16 << 20, (len(d) - start) * 255): red(f'{where}: invalid LZ4 cache length {size}')
        parts, end = [], start
        try:
            for offset in range(0, size, SNOWDROP_BLOCK):
                end, block = snowdrop_lz4_block(d, end, min(SNOWDROP_BLOCK, size - offset))
                parts.append(block)
        except (IndexError, ValueError) as e: red(f'{where}: incomplete LZ4 cache block at {end:#x}: {e}')
        out.extend(snowdrop_objects(b''.join(parts), where))
    return out


def snowdrop_shaders(d, label, wrapped=True):
    """Snowdrop's BERG data slices: compressed shader records have a 20-byte header {0xabcd00c5 / 0xabcd00c6, flags, 0, raw length, stored length}, then zlib / zstd data.
    Kingdom Battle uses c5 with zlib (0x838-byte controls, including headerless compute), sometimes inside another zstd chunk; Sparks of Hope uses c6 with zstd. Their shader section layout is the same.
    The shader object inside keeps each control section immediately before its code area; its own +0x20 and +0x704 give their lengths. Both sections are byte-packed, without alignment.
    Sparks of Hope's base shader slice has 17,931 records with 18,016 stages (85 hold a second stage), and its update slice adds 443 records. Other assets use bare zstd frames or
    uncompressed data without this header. Some cache records are wrapped in zstd chunks; only decoded frames starting with the cache header are shader assets. Shader programs hold one stage; pairs are selected at draw time.
    Scan by the record header and peek at decoded chunk headers, not by slice names: compressed bytes can contain a coincidental frame header, which is not another asset."""
    chunks = list(snowdrop_wrapped(d, label)) if wrapped else []
    out = [] if not wrapped else snowdrop_zlib(d, label); ci = 0
    if wrapped and d[:8] == b'BERG\x17\0\0\0': out.extend(snowdrop_lz4_shaders(d, label))
    for m in re.finditer(SNOWDROP_RECORD, d):
        h = m.start()
        while ci < len(chunks) and h >= chunks[ci][1]: ci += 1
        if ci < len(chunks) and h >= chunks[ci][0]: continue   # literal bytes inside a zstd block are not a separately stored record
        if h + 24 > len(d): continue
        zstd = d[h] == 0xc6
        if zstd:
            if d[h + 20:h + 24] != ZSTD_MAGIC: continue
        elif d[h + 20] & 0xf != 8 or int.from_bytes(d[h + 20:h + 22], 'big') % 31: continue
        nraw, nstored = struct.unpack_from('<II', d, h + 12)
        if not nstored or h + 20 + nstored > len(d): red(f'{label} Snowdrop record @{h:#x}: stored bytes out of bounds')
        stored = d[h + 20:h + 20 + nstored]
        raw = zstd_mod().decompress(stored) if zstd else zlib.decompress(stored)
        if len(raw) != nraw: red(f'{label} Snowdrop record @{h:#x}: expected {nraw} raw bytes, got {len(raw)}')
        out += snowdrop_objects(raw, f'{label}#SNOWDROP@{h:#x}')
    for h, _, raw in chunks:
        out += snowdrop_shaders(raw, f'{label}#SDFZSTD@{h:#x}', wrapped=False)
    return out

NEEDLE = b'HNSHV002'
NEEDLE_RECORD = {False: (0x90, 0x760, 0x20), True: (0x98, NVN2_KEY_CTL, 0x30)}   # by nvn2_ctl: the descriptor's length (its control offset), the least control length, where the control holds its own
def needle_shaders(d, label, offsets=None):
    """Needle shader containers, embedded in main and in GFD's GSC files inside CRI CPKs (Persona 5 Royal). HNSHV002 +8 is the container's whole length, big-endian. Variant and reflection
    metadata varies; each NVN payload has a 0x90-byte little-endian section descriptor immediately before its control section: +0x30 control offset (0x90), +0x34 code offset, +0x38 code
    length, +0x3c stored control span. Both regions must fit this container, not merely the enclosing file. NVN1's control header gives its own length: SONIC FORCES has a record with
    0x80 bytes of trailing data in the stored span. Each payload is a separate program, including the 121 post-effect variants in one main container; vertex/pixel pairs exist only at draw time.
    An NVN2 payload (Switch 2: Sonic Frontiers Definitive Edition's main and raw/NeedleShader.pac) has the same descriptor fields, but the descriptor is 0x98 bytes (its control offset)
    and the control section 0xd8, its own length at its +0x30 (nvn2_ctl), with the code right after it; the payload's kind follows from its control section (NEEDLE_RECORD)."""
    out = []
    for h in ((m.start() for m in re.finditer(NEEDLE, d)) if offsets is None else offsets):
        if h + 12 > len(d): continue
        size = struct.unpack_from('>I', d, h + 8)[0]
        if size < min(a + b for a, b, _ in NEEDLE_RECORD.values()) or size > len(d) - h: continue   # a literal magic string in executable code is not a container
        end = h + size; c = d.find(CTL_MAGIC, h + 12, end)
        while c >= 0:
            nvn2 = nvn2_ctl(d[c:min(c + NVN2_KEY_CTL, end)])
            desc, cmin, own = NEEDLE_RECORD[nvn2]
            if size < desc + cmin: break   # too small for this kind of payload: not a container (as before NVN2 payloads were read)
            s = c - desc
            if s < h + 12 or c + cmin > end: red(f'{label} NEEDLE @{h:#x}: incomplete NVN section at {c:#x}')
            co, ko, kn, cn = struct.unpack_from('<4I', d, s + 0x30)
            control_size = struct.unpack_from('<I', d, c + own)[0]
            if co != desc or not cmin <= control_size <= cn or (nvn2 and control_size != cn):
                red(f'{label} NEEDLE @{h:#x}: invalid control offset or control length at {s:#x}')
            if ko < co + cn or not kn or max(co + cn, ko + kn) > end - s:
                red(f'{label} NEEDLE @{h:#x}: NVN section at {s:#x} is outside its HNSHV002 container')
            ctl, code = d[c:c + control_size], d[s + ko:s + ko + kn]
            st = glslc_stage(ctl, code)
            why = check(label, st, ctl, code) if st else 'unknown shader stage'
            if why: red(f'{label} NEEDLE @{h:#x}: NVN section at {s:#x}: {why}')
            out.append((f'{label}#NEEDLE@{s:#x}', st, ctl, code))
            c = d.find(CTL_MAGIC, s + ko + kn, end)
    return out

PACX4_ROOTS = {b'PACx403L': b'PACx402L', b'PACx405L': b'\0\0\0\x00405L'}
def pacx4_unchunk(d, at, chunks, n, where):
    """The bytes of a PACx 4 part: its chunks, (stored length, length) each, back to back in d from at; a chunk whose two lengths are equal is stored as it is, the others are LZ4 blocks"""
    out = bytearray()
    for c, u in chunks:
        raw = span(d, at, c, where)
        if c != u:
            try: raw = lz4_block(raw, u)
            except ValueError as e: red(f'{where}: invalid LZ4 chunk at {at:#x}: {e}')
        out += raw
        at += c
    if len(out) != n: red(f'{where}: its chunks give {len(out):#x} bytes, its length is {n:#x}')
    return bytes(out)

PACX402 = b'PACx402L'
def pacx402_outer(d):
    """OLYMPIC GAMES TOKYO 2020's NeedleShader.pac (in its musashi CPKs): a PACx 402 file whose root is itself LZ4-chunked at the end of the file, as in PACx 403 but with no dependency
    table: +0x0c the file's length, +0x10 the root's offset, stored length and length, +0x20 a u32 chunk count, then (stored length, length) u32 pairs; the root is a plain PACx 402
    archive whose blocks lie in this file (pacx4_parts). A plain 402 root (+0x10 holds its tree length, not an offset) fails these checks.
    → (root offset, stored length, length, chunks), or None"""
    if len(d) < 0x2c or bytes(d[:8]) != PACX402: return None
    size, roff, rstored, rlen = struct.unpack_from('<IIII', d, 0x0c)
    n, = struct.unpack_from('<I', d, 0x20)
    if size != len(d) or not 0 < n <= 0x10000 or 0x24 + 8 * n > roff or roff + rstored > len(d) or not rstored or rlen < 0x30: return None
    chunks = list(struct.iter_unpack('<II', d[0x24:0x24 + 8 * n]))
    if sum(c for c, _ in chunks) != rstored or sum(u for _, u in chunks) != rlen or any(c > u for c, u in chunks): return None
    return roff, rstored, rlen, chunks

def pacx4_parts(d, label):
    """Hedgehog Engine 2's PACx 403 and 405 archives. Header: +0x10 the root's offset, stored length and length, +0x20 the
    length of the dependency table at +0x30 (archives this one needs; 1,068 of the game's have one), +0x24 that of the root's chunk table after it: a u32 count, then (stored length,
    length) u32 pairs. The root has a PACx 402 header in 403, or a 405 header with a zero signature in 405. Both give the length of the type and file trees (from +0x30) at +0x10 and
    that of the block table after them at +0x14 (0 when the root holds the
    resources itself): a u64 count and a pointer to 0x20-byte entries (name pointer; stored length, length, offset in this file, chunk count, all u32; pointer to the chunk pairs).
    Each block has its resources as they are. A zero name pointer denotes an unnamed block. Only archives whose root names a shader type have their blocks decoded.
    → (name, bytes) of the root and of each block"""
    magic = bytes(d[:8]); outer = pacx402_outer(d) if magic == PACX402 else None
    root_magic = PACX402 if outer else PACX4_ROOTS[magic]
    where = f'{label}: PACx {magic[4:7].decode()}'
    root_version = root_magic[4:7].decode()
    if outer: roff, rstored, rlen, chunks = outer
    else:
        roff, rstored, rlen, deps, ctab = field(d, '<III4xII', 0x10, f'{where} header')
        table = f'{where} root chunk table'
        n, = field(d, '<I', 0x30 + deps, table)
        if not n or 4 + 8 * n > ctab: red(f'{where} root chunk count {n} in a table of {ctab:#x} bytes')
        chunks = list(struct.iter_unpack('<II', span(d, 0x34 + deps, 8 * n, table)))
        if sum(c for c, _ in chunks) != rstored: red(f'{where} root chunks do not add up to its stored length {rstored:#x}')
    root = pacx4_unchunk(d, roff, chunks, rlen, f'{where} root')
    if root[:8] != root_magic: red(f'{where} root is not a PACx {root_version} archive')
    if b'Shader' not in root: return []   # the type tree names no shader type (VertexShader, PixelShader, ComputeShader in NeedleShader.pac)
    trees, info = field(root, '<II', 0x10, f'{label}: PACx {root_version} root header')
    out = [('root', root)]
    if not info: return out
    nb, tab = field(root, '<QQ', 0x30 + trees, f'{where} block table')
    blocks = list(struct.iter_unpack('<QIIIIQ', span(root, tab, 0x20 * nb, f'{where} block entries')))
    if 0x10 + sum(0x20 + 8 * b[4] for b in blocks) != info: red(f'{where} block table is not {info:#x} bytes')
    for i, (name, stored, ln, off, nch, cptr) in enumerate(blocks):
        nm = root[name:root.find(b'\0', name)].decode('utf-8', 'replace') if 0 < name < len(root) else str(i)
        cks = [struct.unpack_from('<II', span(root, cptr + 8 * k, 8, f'{label}/{nm}: chunk {k}')) for k in range(nch)]
        if sum(c for c, _ in cks) != stored: red(f'{label}/{nm}: the chunks do not add up to the block\'s stored length {stored:#x}')
        out.append((nm, pacx4_unchunk(d, off, cks, ln, f'{label}/{nm}')))
    return out

IDRK, PDRK = b'IDRK0000', b'PDRK0000'
def _idrk_header_valid(d, o):
    if o < 0 or o + 0x30 > len(d) or d[o:o + 8] != IDRK: return False
    esz, csz = struct.unpack_from('<QQ', d, o + 8)
    return 0x30 <= esz <= len(d) - o and csz <= esz

def _idrk_next_boundary(d, o):
    """Next validated IDRK entry header at or after offset o, or None."""
    n = len(d)
    while o < n:
        o = d.find(IDRK, o)
        if o < 0 or o + 0x30 > n: return None
        if _idrk_header_valid(d, o):
            esz = struct.unpack_from('<Q', d, o + 8)[0]
            nxt = o + esz
            if nxt == n or _idrk_header_valid(d, nxt): return o
            a16 = (nxt + 15) & ~15
            if a16 != nxt and _idrk_header_valid(d, a16): return o
            a64k = (nxt + 0xffff) & ~0xffff
            if a64k != nxt and _idrk_header_valid(d, a64k): return o
        o += 8
    return None

def idrk_entries(d, start=0, end=None):
    """Koei Tecmo RDB data files (Hyrule Warriors: Age of Calamity: asset/*.rdb.bin*, asset/data/*.file) are a run of IDRK entries: 'IDRK0000', u64 entry length, u64 stored length, u64 length,
    u32 0, u32 file KTID, u32 type KTID, u32 flags, a few parameter words, and the stored data at the end of the entry. Entries follow each other directly, some after padding (to 64 KB).
    ROMANCE OF THE THREE KINGDOMS 8 REMAKE's RDB (0002/root.rdb and system.rdb, indexed by .rdx) keeps the entries in .fdata files named by KTID, each starting with 'PDRK0000' and u64 0x10
    (its length), and in data/*.file as before; its entries have u32 1 or 0 where Age of Calamity's have 0, and pad to 16 bytes.
    → (start of the stored data, its end, flags) for each entry starting in [start, end)"""
    limit = len(d) if end is None else min(end, len(d))
    o = start
    while o + 0x30 <= limit:
        if d[o:o + 8] != IDRK:
            o = d.find(IDRK, o, limit)
            if o < 0 or o + 0x30 > limit: return
        esz, csz = struct.unpack_from('<QQ', d, o + 8)
        if esz < 0x30 or csz > esz or o + esz > len(d):
            o += 8
            continue
        yield o + esz - csz, o + esz, struct.unpack_from('<I', d, o + 0x2c)[0]
        o += esz

def idrk_jobs(files, heads, parts=16, min_size=256 << 20):
    """Split large IDRK / PDRK archives (Wo Long's 6.13 GB 0x38f972af.fdata: 64,284 entries, 18.30 GB inflated) at validated IDRK entry boundaries so workers scan and deduplicate slices in parallel."""
    from romfs import mmap
    jobs, paths = [], set()
    for p, r in files:
        if heads[p] not in (IDRK, PDRK): continue
        n = os.path.getsize(p)
        if n < min_size: continue
        step = max(n // parts, 128 << 20)
        cuts = [0]
        with open(p, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            pos = step
            while pos < n:
                c = _idrk_next_boundary(d, pos)
                if c is None: break
                if c > cuts[-1]: cuts.append(c)
                pos = max(pos + step, c + step)
        if len(cuts) <= 1: continue
        cuts.append(n)
        for a, b in zip(cuts, cuts[1:]):
            jobs.append((p, r, (IDRK, a, b)))
        paths.add(p)
    return jobs, paths

def idrk_data(d, a, b, flags, head=None):
    """An entry's data. Flag 0x100000 alone = zlib in chunks (Age of Calamity): u32 stored length + a zlib stream each, a zero length ends; the chunks inflate to at most 16 KB.
    Flag 0x400000 = chunks of another form (ROMANCE OF THE THREE KINGDOMS 8 REMAKE): u16 stored length, 8 bytes that the reader does not need, the stream; a zero length ends, and each chunk
    inflates to at most 16 KB (0x4000, which LZ4 is given as the most). The streams are LZ4 blocks when 0x100000 is set too, zlib otherwise: of that game's 51,655 entries, 49,620 have flags
    0x500000, 2,026 have 0x400000 and 9 are stored (0); all of them inflate to the length in their header. Anything else is stored. head: only the first bytes"""
    import zlib
    new, lz4b = flags & 0x400000, flags & 0x500000 == 0x500000
    if not flags & 0x500000: return d[a:min(b, a + head) if head else b]
    out = []
    while a + 4 <= b:
        if new: cs = struct.unpack_from('<H', d, a)[0]; a += 10
        else: cs = struct.unpack_from('<I', d, a)[0]; a += 4
        if not cs: break
        if lz4b:
            r = lz4_block(d[a:a + cs], min(0x4000, LZ4_MAX_RATIO * cs), check_size=False)
            if head: return r[:head]
        elif head: return zlib.decompressobj().decompress(d[a:a + min(cs, 1024)], head)
        else: r = zlib.decompress(d[a:a + cs])
        out.append(r); a += cs
    return b''.join(out)

def idrk_shaders(path, label, start=0, end=None):
    """Koei Tecmo's KTGL keeps its shaders in G2S containers ('_S2G3000', type KTID 0x7bcd279f in Age of Calamity: 23,108 entries in three RDB files, 2.3 GB inflated; Wo Long's 0x38f972af.fdata: 64,165 entries, 18.30 GB inflated),
    each a material's variations as GLSLC compiler outputs (glslc_shaders). One '_DOK0000' container (type KTID 0x20a6a0bb, the engine's system resources) holds bare GLSLC outputs without a G2S wrapper.
    Deduplicates per entry so large shader archives do not hold gigabytes of duplicate shader bytes in memory before uniq_keys runs."""
    from romfs import mmap
    uniq, pairs = {}, set()
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for a, b, flags in idrk_entries(d, start, end):
            if idrk_data(d, a, b, flags, 4) not in (b'_S2G', b'_DOK'): continue
            entry = glslc_shaders(idrk_data(d, a, b, flags), f'{label}#IDRK@{a:#x}', need=False)
            for shader in entry:
                where, st, ctl, code = shader
                key = skey(ctl, code)
                first = uniq.get(key)
                if first is None:
                    uniq[key] = _spool_put(where, st, ctl, code)
                elif not (isinstance(first[2], SpoolRef) and first[2].digest == _spool_digest(ctl, code)) and not same_shader(first[2:4], (ctl, code)):
                    red(f'key {key} is the same but the control section or code area differs ({where})')
            pairs.update(var_pairs(entry))
    return uniq, pairs

G2S, SPKG = b'_S2G3000', b'SPKG'
def kt_gz(d):
    """Koei Tecmo's older chunked zlib (Fire Emblem: Three Houses: the compressed entries of DATA1.bin and the patch*/…/*.gz files): u32 chunk size (0x10000; Pokemon Pokopia's LD_C0_R.BIN also 0x20000 and 0x80000), u32 chunk count, u32 inflated length,
    u32 stored length of each chunk, then the chunks at 0x80 alignment, each a u32 length + one zlib stream, or the plain bytes when the stored length equals the chunk's inflated length (a short last
    chunk, or one that does not compress). → the inflated data, or None when d is not in that form"""
    import zlib
    if len(d) < 16: return None
    cs, n, tot = struct.unpack_from('<III', d)
    if cs < 0x10000 or cs & (cs - 1) or not n or n != (tot + cs - 1) // cs or 12 + 4 * n > len(d): return None
    sizes = struct.unpack_from(f'<{n}I', d, 12); o = (12 + 4 * n + 0x7f) & ~0x7f; out = []
    for i, s in enumerate(sizes):
        if o + s > len(d): return None
        if s == min(cs, tot - i * cs): out.append(bytes(d[o:o + s]))
        else:
            ln = struct.unpack_from('<I', d, o)[0]
            try: out.append(zlib.decompress(d[o + 4:o + 4 + ln]))
            except zlib.error: return None
        o = (o + s + 0x7f) & ~0x7f
    return b''.join(out)

def gust_gz(d):
    """Gust's chunked zlib (Atelier Ryza DX: 156 of its 4,112 *.elixir.gz files, among them PostEffect/pe_pack.elixir.gz with the post effects' 162 GLSLC outputs; the other 3,956 are plain
    'CRAE' archives): chunks of a u32 stored length and one zlib stream (16 KB inflated, the last shorter) until a zero length, which ends the file. → the inflated data, or None when d is
    not in that form"""
    import zlib
    o, out = 0, []
    while o + 4 <= len(d):
        n = struct.unpack_from('<I', d, o)[0]; o += 4
        if not n: return b''.join(out) if out and o == len(d) else None
        if o + n > len(d) or d[o] != 0x78: return None
        z = zlib.decompressobj()
        try: out.append(z.decompress(d[o:o + n]))
        except zlib.error: return None
        if not z.eof or z.unused_data: return None
        o += n
    return None

def ktgl_zl(d):
    """Team Ninja's .ZL_ files (Marvel Ultimate Alliance 3: 5,470 of them; the stage packages STAGE/*/*.pktf.ZL_ hold 405 GLSLC outputs, the terrain's among them): a u32 inflated
    length, then gust_gz's chunks (a u32 stored length and one zlib stream each) up to a zero length. → the inflated data, or None when d is not in that form or its length disagrees"""
    if len(d) < 9 or d[8] != 0x78: return None
    z = gust_gz(memoryview(d)[4:])
    return z if z is not None and len(z) == struct.unpack_from('<I', d, 0)[0] else None

def kt_shaders(d, label, out):
    """Three Houses' KTGL keeps its shaders in SPKG packages (patch*/nx/shader/*.spkg, and 132 entries of DATA1.bin), each holding G2S containers ('_S2G3000', as in Age of Calamity) of GLSLC outputs,
    and in '_SPK4100' packages without G2S (DATA1.bin entry 549, the post effects: 27 outputs); map and model archives in DATA1.bin carry packages of their own. So every inflated file or entry is
    searched for GLSLC outputs, and its SARC archives (the Nintendo layouts, 2D UI) for BNSH, as everywhere else"""
    z = kt_gz(d)
    if z is not None: d = z
    if b'\x91\x68\x86\x19' in d: out.extend(glslc_shaders(d, label, need=False))
    if d[:4] == b'SARC' or b'BNSH\0\0\0\0' in d: scan_blob(d, label, out)

def linkdata_index(path):
    """The index beside a LINKDATA archive, or None: Three Houses' DATA0.bin beside DATA1.bin, Pokemon Pokopia's LI_C0_R.IDX beside LD_C0_R.BIN (247 MB, 12,298 records, 700 GLSLC outputs: the same records and chunks), DRAGON QUEST BUILDERS 2's LINKDATA.IDX beside LINKDATA.BIN (1.1 GB, 59,193 records)"""
    name = os.path.basename(path)
    idx = 'DATA0.bin' if name == 'DATA1.bin' else 'LINKDATA.IDX' if name == 'LINKDATA.BIN' else 'LI_' + name[3:-4] + '.IDX' if name.startswith('LD_') and name.endswith('.BIN') else None
    idx = idx and os.path.join(os.path.dirname(path), idx)
    return idx if idx and os.path.exists(idx) else None

def linkdata_jobs(path, rel, parts=64):
    """A LINKDATA archive's index (linkdata_index; Three Houses' DATA1.bin is 6.9 GB) has 32-byte entries {u64 offset, u64 inflated length, u64 stored length, u64 compressed}. The entries are split into
    ranges of about equal stored size, one scan job each. → [(path, rel, (first entry, end entry)), …], or None when there is no index beside the file"""
    idx = linkdata_index(path)
    if not idx: return None
    n = os.path.getsize(idx) // 32; step = os.path.getsize(path) / parts; jobs, lo = [], 0
    with open(idx, 'rb') as f: ents = [struct.unpack('<QQQQ', f.read(32)) for _ in range(n)]
    for i in range(1, n + 1):
        if i == n or ents[i][0] >= (len(jobs) + 1) * step: jobs.append((path, rel, (lo, i))); lo = i
    return jobs

def linkdata_shaders(path, rel, rng, out):
    from romfs import mmap
    index = linkdata_index(path)
    if not index: return red(f'{path}: the LINKDATA index its scan jobs were planned from is gone')
    with open(index, 'rb') as f: idx = f.read()
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for i in range(*rng):
            off, n, stored, comp = struct.unpack_from('<QQQQ', idx, i * 32)
            if n: kt_shaders(d[off:off + (stored if comp else n)], f'/{rel}#{i}', out)

PKZL, PGDAT = b'pkzl', b'DAT\0'
PG_STAGES = {b'VSO\0': 'vs', b'HSO\0': 'hs', b'DSO\0': 'ds', b'GSO\0': 'gs', b'PSO\0': 'ps', b'CSO\0': 'cs'}
def pkz_entries(path):
    """A PlatinumGames PKZ archive (Bayonetta 3: 72 in the RomFS root, 14 GB): 'pkzl', u32 version 0x20000, u64 archive length, u32 file count, u32 entry table offset (0x20), u32 name table length,
    u32 alignment (0x1000); then one 0x20-byte entry per file {u32 name offset, u32 compression name offset (both into the name table right after the entries), u64 length, u64 offset,
    u64 stored length}. ASTRAL CHAIN's version 0x10000 uses the same layout (82 archives, 8,556 ZStandard entries); its last header word is zero instead of the v2 alignment.
    The compression is named per entry: 'OodleKraken' (main+0xcbdf80 maps it to 0xc9 and reads it through Oodle's streaming decoder), 'ZStandard' (0x65) or 'None'.
    → [(name, compression, offset, stored length, length)], or None when path is no PKZ"""
    with open(path, 'rb') as f:
        h = f.read(0x20)
        if h[:4] != PKZL: return None
        ver, _, n, eo, nl = struct.unpack_from('<IQIII', h, 4)
        if ver not in (0x10000, 0x20000): red(f'{path}: PKZ version {ver:#x}: only 0x10000 and 0x20000 are known')
        f.seek(eo); t = f.read(0x20 * n + nl)
    nm = lambda o: t[0x20 * n + o:t.index(b'\0', 0x20 * n + o)].decode()
    return [(nm(a), nm(c), off, csz, usz) for a, c, usz, off, csz in struct.iter_unpack('<IIQQQ', t[:0x20 * n])]

def pkz_jobs(files, parts=64):
    """Every entry of every PKZ in ranges of about equal stored length (all of Bayonetta 3's shaders are in root_000.pkz, but no file name is relied on). → ([(path, rel, entries), …], the PKZ paths)"""
    pk = [(p, r, pkz_entries(p)) for p, r in files if p.endswith('.pkz')]
    pk = [x for x in pk if x[2] is not None]
    jobs, step = [], sum(e[3] for _, _, es in pk for e in es) / parts
    for p, r, es in pk:
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
    return jobs, {p for p, _, _ in pk}

def pkz_shaders(path, rel, ents, out):
    """A range of PKZ entries (pkz_jobs), each decoded and scanned like a loose file: Oodle Kraken through the game's own decoder in the Mac host (oodle)"""
    with open(path, 'rb') as f:
        for name, comp, off, csz, usz in ents:
            f.seek(off); c = f.read(csz)
            if comp == 'None': d = c
            elif comp == 'OodleKraken': d = oodle(c, usz)
            elif comp == 'ZStandard': d = zstd_mod().decompress(c)
            else: red(f'/{rel}/{name}: compression {comp!r} is not known')
            if len(d) != usz: red(f'/{rel}/{name}: {len(d)} bytes decoded, the entry says {usz}')
            scan_blob(d, f'/{rel}/{name}', out)

RPF6, RGXD = b'RPF6', b'rgxd'
def rpf_jobs(files, mains, parts=64):
    """Every file of every Rockstar RPF6 archive in ranges of about equal stored length (Red Dead Redemption: 134 archives, 11 GB; its shaders are the .nvn effects in shaders.rpf, but no
    file name is relied on). The entry and name tables are AES encrypted with a key in main (rpf6.py find_key): the first main that opens the first archive gives it.
    → ([(path, rel, (RPF6, key, entries)), …], the RPF6 paths)"""
    import rpf6
    rp = [(p, r) for p, r in files if rpf6.header(p) is not None]
    if not rp: return [], set()
    key = next((k for m in mains if (k := rpf6.find_key(m, rp[0][0])) is not None), None)
    if key is None: red(f'/{rp[0][1]}: an encrypted RPF6 archive, and no 32-byte window of main decrypts its first entry to the root directory')
    arcs = [(p, r, rpf6.Rpf(p, key).files) for p, r in rp]
    jobs, step = [], max(1, sum(e[2] for _, _, es in arcs for e in es) / parts)
    for p, r, es in arcs:
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[2]
            if size >= step: jobs.append((p, r, (RPF6, key, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (RPF6, key, tuple(cur))))
    return jobs, {p for p, _ in rp}

def rpf_shaders(path, rel, key, ents, out):
    """A range of RPF6 files (rpf_jobs), each zstd-decoded and scanned like a loose file"""
    import rpf6
    r = rpf6.Rpf.__new__(rpf6.Rpf); r.path, r.key = path, key   # the entries came with the job; only read() is needed
    z = zstd_mod()
    with open(path, 'rb') as f:
        for e in ents: scan_blob(r.read(f, e, z), f'/{rel}/{e[0]}', out)

EA_ARCHIVE = b'EAARCHIVE'

def version_archive_jobs(files, romfs, mains, kind):
    """Give each archive the main of its own version for key discovery. DLC uses the newest main."""
    roots = [(os.path.abspath(r).rstrip('/') + '/', m) for r, m in zip(romfs, mains)]
    jobs = []
    for path, rel in files:
        full = os.path.abspath(path)
        module = next((m for r, m in roots if full.startswith(r)), mains[-1])
        jobs.append((path, rel, (kind, module)))
    return jobs, {p for p, _, _ in jobs}

def ea_jobs(files, heads, romfs, mains):
    from easf.reader import recognizes
    return version_archive_jobs(((p, r) for p, r in files if recognizes(heads[p])), romfs, mains, EA_ARCHIVE)

def rgxd_shaders(d, label):
    """A RAGE effect ('rgxd', Red Dead Redemption's .nvn files in shaders.rpf: 131 effects, 3,413 shaders, 2,089 vertex and 1,324 pixel): after the effect's parameter names, each shader is a
    record {u32 length, u32 0x19866891 (GLSLC's magic), u32 code length, u32 control length}, then the code area, then the control section. The records are packed (not 4-aligned).
    919 of the 3,413 control sections are 12·n bytes longer than their own length (control +0x20, n = 1…11); the extra bytes stay with the section (ctl_len keys on its own length).
    The first word is not the record's own length (0x2df8 for a 0x500 + 0x880 shader); it is not needed to find the shaders"""
    out, n = [], sum(1 for _ in re.finditer(re.escape(CTL_MAGIC), d))
    for m in re.finditer(b'\x91\x68\x86\x19', d):
        h = m.start() - 4
        if h < 0 or h + 16 > len(d): continue
        _, _, nk, nc = struct.unpack_from('<4I', d, h)
        if h + 16 + nk + nc > len(d): continue
        code, ctl = d[h + 16:h + 16 + nk], d[h + 16 + nk:h + 16 + nk + nc]
        st = glslc_stage(ctl, code) if nvn2_ctl(ctl) or (ctl[:4] == CTL_MAGIC and len(ctl) >= 0x760) else None
        if st and not check(label, st, ctl, code): out.append((f'{label}#RGXD@{h:#x}', st, ctl, code))
    if len(out) != n: print(f'[RED] {label}: {n} control sections, {len(out)} shader records read; the rest are left out', flush=True)
    return out

def d11_pack_shaders(path, label, out):
    """Double Eleven's resource pack (Red Dead Redemption's d11extra/langselect.pkdswitch, LEGO Harry Potter Collection's launcher_dll/launcher.pkdswitch): the data file holds the members one
    after another, its index beside it (.pkiswitch) is u32 version 3, u32 0, u32 member count, then per member {u32 length, u32 stored length, u32 offset in the data file, u32 name hash}.
    Stored length 0 marks an uncompressed (raw) member of `length` bytes at `offset` (LEGO Harry Potter's member 90 of 158: length 8, stored 0, off 0x885b87, member 91 at 0x885b8f); a non-zero
    stored length differing from `length` is one zlib stream. Every member's decoded or raw bytes are scanned for shaders (whole GLSLC outputs in langselect members 4 and 5 and launcher
    members 68, 69, 77 and 78; the other members are textures ('DFvN'), fonts ('BMF') and metadata)"""
    stem, ext = os.path.splitext(path)
    with open(stem + ext.replace('.pkd', '.pki', 1), 'rb') as f: idx = f.read()
    with open(path, 'rb') as f: d = f.read()
    if len(idx) < 12: red(f'{label}: the pack index is cut short ({len(idx)} bytes)')
    ver, _, n = struct.unpack_from('<3I', idx)
    if ver != 3: red(f'{label}: pack index version {ver}: only 3 is known')
    if 12 + 16 * n > len(idx): red(f'{label}: the pack index lists {n} members but holds {(len(idx) - 12) // 16}')
    ents = [struct.unpack_from('<4I', idx, 12 + 16 * k) for k in range(n)]
    seen = {}
    for k, (size, stored, off, h) in enumerate(ents):
        if stored or size: seen.setdefault((off, size, stored), (k, h))
    spans = sorted((off, off + (stored or size), size, stored, k, h) for (off, size, stored), (k, h) in seen.items())
    end, end_k = -1, -1
    for i, (off, stop, size, stored, k, h) in enumerate(spans):
        if not stored:
            if off < end: red(f'{label}: member {k} ({h:08x}) at {off:#x} overlaps member {end_k} ending at {end:#x}')
            if i + 1 < len(spans) and stop > spans[i + 1][0]:
                red(f'{label}: member {k} ({h:08x}) has stored length 0 and length {size}, overlapping member {spans[i + 1][4]} at {spans[i + 1][0]:#x}')
        if stop > end: end, end_k = stop, k
    for k, (size, stored, off, h) in enumerate(ents):
        nbytes = stored or size
        if off + nbytes > len(d): red(f'{label}: member {k} runs past the end of the data file')
        m = d[off:off + nbytes]
        if stored and stored != size:
            try: m = zlib.decompress(m)
            except zlib.error as e: red(f'{label}: member {k} ({h:08x}) is no zlib stream: {e}')
            if len(m) != size: red(f'{label}: member {k} ({h:08x}) inflates to {len(m)} bytes, the index says {size}')
        lb = f'{label}#{h:08x}'
        found = []; scan_blob(m, lb, found)
        if not found: found = glslc_shaders(m, lb, need=False)
        out.extend(found)

UBIART_IPK = bytes.fromhex('50ec12ba')
def ipk_shaders(path, rel, out):
    """A UbiArt IPK archive (Rayman Legends: Definitive Edition, version 7, 0x38-byte header, directory then name; Just Dance 2022, version 5, 0x30-byte header, name then directory or directory then name).
    Big-endian: magic 0x50EC12BA, version, platform, +0xc base offset (the data start), +0x10 file count; entries from the header end: u32 offset count, u32 size, u32 compressed size
    (0: stored), u64 time, u64 offset × count (from the base), two u32+string fields, u32 CRC/path_id, u32 flags/0. Compressed entries are zlib. The shaders are whole GLSLC outputs in the
    engine's .fxb effect files (enginedata/shaders/compiled/nx: renderpct, afterfx, font, movie, …); shaders_dev/ holds a development build of the same effects with other keys, which
    the game does not ask for. Only the .fxb entries are read: the .ckd cooked assets hold none"""
    label = f'/{rel}'
    with open(path, 'rb') as f:
        h = f.read(0x30)
        if len(h) < 0x30: red(f'{label}: {len(h)} bytes, shorter than a UbiArt IPK header (0x30)')
        ver, plat, base, n = struct.unpack_from('>IIII', h, 4)
        if ver not in (5, 7): red(f'{label}: UbiArt IPK version {ver} (only versions 5 and 7 are read)')
        hdr_len = 0x30 if ver == 5 else 0x38
        if hdr_len > 0x30:
            h += f.read(hdr_len - 0x30)
            if len(h) < hdr_len: red(f'{label}: {len(h)} bytes, shorter than a UbiArt IPK header ({hdr_len:#x})')
        t = f.read(max(base - hdr_len, 0))
        if base < hdr_len or len(t) != base - hdr_len: red(f'{label}: the IPK header puts its data at {base:#x}, outside the file')
        # Version 7 on platform 12 (Valiant Hearts) repeats the file count at +0x38
        # instead of +0x34. Check the platform too: a single entry's offset count can also be 1.
        p = 4 if ver == 7 and plat == 12 and h[0x34:] == bytes(4) and t[:4] == h[0x10:0x14] else 0
        for i in range(n):
            try:
                noff, size, csize = struct.unpack_from('>III', t, p); p += 20
                if p + 8 * noff > len(t): raise struct.error('offset list truncated')
                off = struct.unpack_from('>Q', t, p)[0] if noff else 0; p += 8 * noff
                l1 = struct.unpack_from('>I', t, p)[0]
                if p + 4 + l1 > len(t): raise struct.error('entry string 1 truncated')
                s1 = t[p + 4:p + 4 + l1].decode('latin1'); p += 4 + l1
                l2 = struct.unpack_from('>I', t, p)[0]
                if p + 4 + l2 + 8 > len(t): raise struct.error('entry string 2 or trailer truncated')
                s2 = t[p + 4:p + 4 + l2].decode('latin1'); p += 4 + l2 + 8
                # Version 5 archives can store either (name, directory) or (directory, name).
                # Only .fxb entries are read, so check the suffix (works even for empty or slashless directories).
                d, fname = (s2, s1) if ver == 5 and not s2.endswith('.fxb') else (s1, s2)
                name = f'{d}/{fname}' if d and not d.endswith('/') else d + fname
            except struct.error: red(f'{label}: entry {i} of {n} runs past the IPK table ({len(t) + hdr_len:#x} bytes): not the layout of a version {ver} archive')
            if not name.endswith('.fxb') or '/shaders_dev/' in '/' + name: continue
            f.seek(base + off); b = f.read(csize or size)
            if len(b) != (csize or size): red(f'{label}/{name}: the entry at {base + off:#x} runs past the end of the archive')
            if csize:
                try: b = zlib.decompress(b)
                except zlib.error as e: red(f'{label}/{name}: invalid zlib stream ({e})')
            if len(b) != size: red(f'{label}/{name}: {len(b)} bytes decoded, the entry says {size}')
            found = []
            scan_blob(b, f'{label}/{name}', found)
            if not found: found = glslc_shaders(b, f'{label}/{name}', need=False)
            out += found

VU_APF = b'FPUV'   # Vector Unit's asset package ('.apf')
APF_HEADER = 0x3c

def fnv1a32(d):
    """FNV-1a, 32 bits: what Vector Unit's APF packages check their header, directory and entries with"""
    h = 0x811c9dc5
    for c in d: h = (h ^ c) * 0x01000193 & 0xffffffff
    return h

def apf_decompress(raw, usz, comp, where):
    """One APF entry's data: compression 0 = stored, 1 = zlib, 5 = one LZ4 block. None for another compression (the caller counts them in one [WARN] per package)"""
    if comp == 0:
        if len(raw) != usz: red(f'{where}: {len(raw):#x} stored bytes, the entry says {usz:#x}')
        return raw
    if comp == 1:
        # RFC 1951 deflate max expansion is 1032:1 (258 bytes per 2-bit match); reject an inflated-size bomb before decoding.
        if usz > 1032 * len(raw): red(f'{where}: {usz:#x} bytes from {len(raw):#x} stored is more than a zlib stream can hold (1032 to 1)')
        dec = zlib.decompressobj()
        try: m = dec.decompress(raw, usz + 1)
        except zlib.error as e: red(f'{where}: invalid zlib stream ({e})')
        if not dec.eof or dec.unused_data or len(m) != usz:
            red(f'{where}: {len(m):#x} bytes decoded, the entry says {usz:#x}')
        return m
    if comp == 5:
        try: return lz4_block(raw, usz)
        except ValueError as e: red(f'{where}: {e}')
    return None

def apf_entries(f, size, label):
    """The directory of a Vector Unit APF package (Beach Buggy Racing 2: Island Adventure, 0100C43012344000: one 343 MB Assets.apf of 7,749 entries). Little-endian header of 0x3c bytes:
    'FPUV', u32 version (7), u32 directory offset, u32 entry count, u32 directory length, u32 FNV-1a of the directory, the platform's name ('Switch', 32 bytes NUL-padded), u32 FNV-1a of
    the 0x38 bytes before it. Per entry: its name ('<asset type>/<asset path>', NUL-terminated), u32 offset, u32 length, u32 stored length, u32 FNV-1a of the decoded data, u16 the asset
    type's version, u16 compression (apf_decompress). 'Assets/AssetData' (zlib) lists every asset by type, without offsets.
    → [(name, offset, length, stored length, compression)], every non-empty entry checked to lie in [APF_HEADER, size] without overlapping the directory [at, at + dlen)"""
    h = f.read(APF_HEADER)
    if len(h) < APF_HEADER: red(f'{label}: {len(h)} bytes, shorter than a Vector Unit APF header ({APF_HEADER:#x})')
    if h[:4] != VU_APF: red(f'{label}: magic {h[:4]!r}, not a Vector Unit APF package ({VU_APF!r})')
    ver, at, n, dlen, dsum = struct.unpack_from('<5I', h, 4)
    if ver != 7: red(f'{label}: Vector Unit APF version {ver} (only version 7 is read)')
    if fnv1a32(h[:0x38]) != struct.unpack_from('<I', h, 0x38)[0]: red(f'{label}: the APF header does not match its FNV-1a sum')
    if at < APF_HEADER or at > size or dlen > size - at: red(f'{label}: the APF directory ({dlen:#x} bytes at {at:#x}) lies outside the file ({size:#x} bytes)')
    if n > dlen // 21: red(f'{label}: the APF directory lists {n} entries, more than fit in its {dlen:#x} bytes')
    f.seek(at); t = f.read(dlen)
    if len(t) != dlen or fnv1a32(t) != dsum: red(f'{label}: the APF directory does not match its FNV-1a sum')
    dend = at + dlen
    p, es = 0, []
    for i in range(n):
        e = t.find(b'\0', p)
        if e < 0 or e + 21 > len(t): red(f'{label}: entry {i} of {n} runs past the APF directory ({dlen:#x} bytes)')
        name = t[p:e].decode('utf-8', 'replace')
        off, usz, csz, _sum, _ver, comp = struct.unpack_from('<4I2H', t, e + 1)
        if csz and (off < APF_HEADER or off > size or csz > size - off or (off < dend and at < off + csz)):
            red(f'{label}/{name}: its {csz:#x} stored bytes at {off:#x} lie outside the APF data ({APF_HEADER:#x}..{size:#x}, directory {at:#x}..{dend:#x})')
        es.append((name, off, usz, csz, comp)); p = e + 21
    if p != len(t): red(f'{label}: {len(t) - p} bytes after the {n} entries of the APF directory')
    return es

def apf_shaders_f(f, size, label, out):
    """Read and scan one Vector Unit APF package from an open binary stream f of length size, entry by entry without reading the package whole."""
    other = collections.Counter()
    seen = set()
    for name, off, usz, csz, comp in apf_entries(f, size, label):
        if not usz and not csz: continue
        if comp not in (0, 1, 5): other[comp] += 1; continue
        span_key = (off, usz, csz, comp)
        if span_key in seen: continue
        seen.add(span_key)
        where = f'{label}/{name}'
        if csz:
            f.seek(off); raw = f.read(csz)
        else:
            raw = b''
        if len(raw) != csz: red(f'{where}: short read ({len(raw):#x} of {csz:#x} bytes)')
        m = apf_decompress(raw, usz, comp, where)
        if m is None: continue
        found = []
        scan_blob(m, where, found)
        if not found and GLSLC_MAGIC in m: found = glslc_shaders(m, where, need=False)
        out += found
    if other:
        print(f'[WARN] {label}: {sum(other.values())} entries not read, their compression (' + ', '.join(f'{c} × {k}' for c, k in sorted(other.items())) +
              ') is not one this reader knows (0 = stored, 1 = zlib, 5 = LZ4)', flush=True)

def apf_shaders(path, rel, out):
    """The entries of a Vector Unit APF package (apf_entries), each decoded and scanned like a file. Beach Buggy Racing 2's shaders are its 233 VuShaderAsset entries (LZ4): a small header,
    then whole GLSLC outputs of a vertex and a pixel program each. No asset type is relied on; the package is read entry by entry, never whole"""
    with open(path, 'rb') as f:
        size = f.seek(0, 2); f.seek(0)
        apf_shaders_f(f, size, f'/{rel}', out)

SIMP_PACKAGE, SIMP_TOC = b'simp', b'toc!'
SIMP_HEADER = SIMP_TOC_HEADER = 0x40
SIMP_LZ4 = struct.Struct('<HHHHI')   # an entry's compression header: u16 2, u16 0x40, u16 3 (one LZ4 block), u16 header length, u32 header + decoded length

def simp_entries(f, size, label):
    """The table of contents of a Thekla package (Order of the Sinking Star, 04002D6025C92000: data/shaders.package and three more). Little-endian: 'simp', u32 1, u64 0, u64 the
    TOC's offset, zero to 0x40. The TOC: 'toc!', u32 0, u32 entry count, zero to 0x40, then per entry u32 name length, the name, a NUL, u64 length, u64 offset.
    → [(name, offset, length)], every entry checked to lie in [SIMP_HEADER, TOC offset]"""
    h = f.read(SIMP_HEADER)
    if len(h) < SIMP_HEADER or h[:4] != SIMP_PACKAGE: red(f'{label}: not a Thekla package ({SIMP_PACKAGE!r})')
    ver, at = struct.unpack_from('<I', h, 4)[0], struct.unpack_from('<Q', h, 0x10)[0]
    if ver != 1: red(f'{label}: Thekla package version {ver} (only version 1 is read)')
    if at < SIMP_HEADER or at > size - SIMP_TOC_HEADER: red(f'{label}: its TOC offset {at:#x} lies outside the file ({size:#x} bytes)')
    f.seek(at); t = f.read(size - at)
    if t[:4] != SIMP_TOC: red(f'{label}: magic {t[:4]!r} at the TOC offset {at:#x}, not {SIMP_TOC!r}')
    n, p, es = struct.unpack_from('<I', t, 8)[0], SIMP_TOC_HEADER, []
    for i in range(n):
        if p + 4 > len(t): red(f'{label}: entry {i} of {n} runs past the TOC')
        ln = struct.unpack_from('<I', t, p)[0]
        if p + 4 + ln + 17 > len(t) or t[p + 4 + ln] != 0: red(f'{label}: entry {i} of {n} runs past the TOC or its name has no NUL')
        name = t[p + 4:p + 4 + ln].decode('utf-8', 'replace')
        length, off = struct.unpack_from('<QQ', t, p + 5 + ln)
        if off < SIMP_HEADER or off > at or length > at - off: red(f'{label}/{name}: its {length:#x} bytes at {off:#x} lie outside the package data ({SIMP_HEADER:#x}..{at:#x})')
        es.append((name, off, length)); p += 21 + ln
    if p != len(t): red(f'{label}: {len(t) - p} bytes after the {n} entries of the TOC')
    return es

def simp_shaders_f(f, size, label, out):
    """Read and scan one Thekla package from an open binary stream f of length size, entry by entry without reading the package whole. Entries with SIMP_LZ4's header are one LZ4
    block each; others are scanned as stored only when they hold GLSLC's magic"""
    for name, off, length in simp_entries(f, size, label):
        where = f'{label}/{name}'
        f.seek(off); raw = f.read(length)
        if len(raw) != length: red(f'{where}: short read ({len(raw):#x} of {length:#x} bytes)')
        m = raw
        if len(raw) >= SIMP_LZ4.size and raw[:2] == b'\x02\x00' and raw[4:6] == b'\x03\x00':
            _, _, _, hl, total = SIMP_LZ4.unpack_from(raw)
            if hl < SIMP_LZ4.size or hl > len(raw) or total < hl: red(f'{where}: a compression header of {hl:#x} bytes for {total:#x} in all, in an entry of {length:#x}')
            try: m = lz4_block(raw[hl:], total - hl)
            except ValueError as e: red(f'{where}: {e}')
        elif GLSLC_MAGIC not in raw: continue
        found = []
        scan_blob(m, where, found)
        if not found and GLSLC_MAGIC in m: found = glslc_shaders(m, where, need=False)
        out += found

def simp_shaders(path, rel, out):
    """The entries of a Thekla package (simp_entries), each decoded and scanned like a file. Order of the Sinking Star's 261 .shader entries are one LZ4 block each, decoding to the
    material's parameters and one whole GLSLC output (258 of them; the other 3 are shared constant blocks); no entry name is relied on"""
    with open(path, 'rb') as f:
        size = f.seek(0, 2); f.seek(0)
        simp_shaders_f(f, size, f'/{rel}', out)

CPK = b'CPK '
def cpk_jobs(files, parts=64):
    """Every entry of every CRI CPK archive in ranges of about equal length (Bayonetta 2: six in the RomFS root, 9.5 GB, 6,091 files, 12 GB of them CRILAYLA-compressed; its shaders are BNSH
    files in shader.dat, shader2.dat and shadereff.dat, but no file name is relied on). → ([(path, rel, entries), …], the CPK paths)"""
    import cpk
    with_head = []
    for p, r in files:
        if p.lower().endswith('.cpk'):
            with open(p, 'rb') as f: h = f.read(4)
            if h != CPK: continue
            try: with_head.append((p, r, cpk.files(p)))
            except (ValueError, struct.error, KeyError, UnicodeDecodeError) as e:   # a layout cpk.py does not read: scanned as a loose file, as before CPKs were read (13 Sentinels and Catherine: Full Body were not checked)
                print(f'[RED] /{r}: the CPK cannot be read ({e}); scanned as one file', flush=True)
    jobs, step = [], sum(e[3] for _, _, es in with_head for e in es) / parts
    for p, r, es in with_head:
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
    return jobs, {p for p, _, _ in with_head}

def cpk_shaders(path, rel, ents, out, trees):
    """Scan CPK entries, including Unity asset bundles, and return their pass pairs and entries needing borrowed trees."""
    import cpk, unityfs
    pairs, deferred = set(), []
    for e in ents:
        try: d = cpk.read(path, e)
        except (ValueError, IndexError) as x:   # a compression cpk.py does not decode: the entry is left out, and the split goes on
            print(f'[RED] /{rel}/{e[0]}: {x}; not scanned', flush=True); continue
        where = f'/{rel}/{e[0]}'
        asset = unity_asset(d) if COMMON is not None else None
        if asset is None:
            scan_blob(d, where, out)
            continue
        member = []
        try: pairs |= unity_shaders(asset, where, member, trees)
        except unityfs.NoTree:
            deferred.append(e)
            continue
        out.extend(member)
    return pairs, deferred

MDB1 = b'MDB1'   # job tag: Media.Vision's MVGL archives (mvgl.py)
def mvgl_stem(name):
    """Media.Vision MVGL paired shader stem: '<stem>_vp.shad' → (stem, 'vs'), '<stem>_fp.shad' → (stem, 'ps'), else None."""
    low = name.lower()
    if low.endswith(('_vp.shad', '_fp.shad')):
        stem = name[:-8]
        if stem and not stem.endswith(('\\', '/')):
            return stem, 'vs' if low.endswith('_vp.shad') else 'ps'
    return None

def mvgl_jobs(files, parts=64):
    """The .shad entries of every Media.Vision MVGL archive (MDB1, wide LZ4 or legacy doboz, mvgl.py), in balanced batches. Non-shader entries are skipped so multi-GB geometry/texture archives are not decompressed; matched <stem>_vp.shad / <stem>_fp.shad entries stay in the same batch for pairing."""
    import mvgl
    found, consumed, errors = [], set(), []
    for path, rel in files:
        try:
            with mvgl.Archive(path) as a:
                entries = [(nm, off, n, cn) for nm, (off, n, cn) in sorted(a.files.items()) if nm.lower().endswith('.shad')]
                wide = a.wide
        except (ValueError, OSError, struct.error, UnicodeDecodeError) as e:
            errors.append((path, rel, (MDB1, None, f'/{rel}: the MVGL cannot be read ({e})'))); consumed.add(path); continue
        consumed.add(path)
        if entries: found.append((path, rel, wide, entries))
    jobs, step = errors, max(sum(e[2] for _, _, _, es in found for e in es) // parts, 1)
    for path, rel, wide, entries in found:
        groups = collections.defaultdict(list)
        for e in entries:
            key = mvgl_stem(e[0])
            groups[(key[0], 0) if key is not None else (e[0], 1)].append(e)
        batch, size = [], 0
        for _, group_entries in sorted(groups.items()):
            batch.extend(group_entries); size += sum(e[2] for e in group_entries)
            if size >= step: jobs.append((path, rel, (MDB1, wide, tuple(batch)))); batch, size = [], 0
        if batch: jobs.append((path, rel, (MDB1, wide, tuple(batch))))
    return jobs, consumed

def mvgl_shaders(path, rel, wide, entries, out):
    """A batch of MVGL .shad entries (mvgl_jobs), each decoded and scanned as a shader container; returns same-archive (<stem>_vp.shad, <stem>_fp.shad) pairs whose decoded stages match."""
    import mvgl
    stems = collections.defaultdict(lambda: {'vs': set(), 'ps': set()})
    with open(path, 'rb') as f:
        for nm, off, n, cn in entries:
            try: d = mvgl.read_entry(f, off, n, cn, wide)
            except (ValueError, OSError) as e: red(f'/{rel}/{nm}: {e}')
            before = len(out)
            scan_blob(d, f'/{rel}/{nm}', out)
            key = mvgl_stem(nm)
            added = out[before:]
            if key is not None and len(added) == 1 and added[0][1] == key[1] and '#NXSH@' in added[0][0]:
                stems[key[0]][key[1]].add(skey(added[0][2], added[0][3]))
    return {(v, p) for stg in stems.values() for v in stg['vs'] for p in stg['ps']}

TTDAT = b'TTDAT'   # job tag: TT Games' indexed .nnx_shaders members (ttdat.py)
def ttdat_jobs(files, parts=64):
    import ttdat
    found, consumed, jobs = [], set(), []
    for path, rel in files:
        if not path.lower().endswith('.dat'): continue
        try: entries = ttdat.entries(path)
        except (ValueError, OSError, struct.error) as e:
            jobs.append((path, rel, (TTDAT, None, str(e)))); consumed.add(path); continue
        if entries is None: continue
        consumed.add(path); found.append((path, rel, entries))
    step = max(sum(e[2] for _, _, entries in found for e in entries) // parts, 1)
    for path, rel, entries in found:
        batch, size = [], 0
        for entry in entries:
            batch.append(entry); size += entry[2]
            if size >= step: jobs.append((path, rel, (TTDAT, tuple(batch)))); batch, size = [], 0
        if batch: jobs.append((path, rel, (TTDAT, tuple(batch))))
    return jobs, consumed


def ttdat_shaders(path, rel, entries, out):
    import ttdat
    with open(path, 'rb') as f:
        for entry in entries:
            label = f'/{rel}/{entry[0]}'
            data = ttdat.read(f, entry, oodle)
            out.extend(ttdat_programs(data, label))


def ttdat_programs(data, label, strict=True):
    """TT's serialized programs: newer code is adjacent; older programs put
    reflection data between the control section and headed code. Bound that
    search by the next program's control section and require one exact match.
    With strict=False (unnamed archive members such as .DATNX), skip accidental
    control-magic bytes in non-shader assets instead of failing.
    """
    if not strict and GLSLC_MAGIC not in data and CTL_MAGIC not in data:
        return []
    glslc_ranges = []
    found = glslc_shaders(data, label, need=False, ranges=glslc_ranges)
    ranges = iter(glslc_ranges)
    start, stop = next(ranges, (len(data), len(data)))
    previous_stop = 0
    controls = [m.start() for m in re.finditer(re.escape(CTL_MAGIC), data)]
    for i, c in enumerate(controls):
        while c >= stop:
            previous_stop = max(previous_stop, stop)
            start, stop = next(ranges, (len(data), len(data)))
        if start <= c: continue   # already read as GLSLC, by location; another program can reuse its control bytes
        if c + 0x760 > len(data):
            if strict: red(f'{label}: truncated control section @{c:#x}')
            continue
        cn, kn = struct.unpack_from('<I', data, c + 0x20)[0], struct.unpack_from('<I', data, c + 0x704)[0]
        end = min(start, controls[i + 1] if i + 1 < len(controls) else len(data))
        candidate = adjacent_shader(data, c, previous_stop, end, require_compute_exit=not strict)
        if candidate is None and cn >= 0x760 and c + cn <= len(data) and kn >= 0x80:
            ctl = data[c:c + cn]
            candidates = []
            for m in re.finditer(b'[xy]\\x56\\x34\\x12', data[c + cn:end]):
                k = c + cn + m.start()
                if k + kn > end: continue
                code = data[k:k + kn]; st = glslc_stage(ctl, code)
                if st and not check(label, st, ctl, code): candidates.append((k, st, ctl, code))
            if len(candidates) == 1: candidate = candidates[0]
        if candidate is None:
            if strict: red(f'{label} control section @{c:#x}: no unique code area in its program')
            continue
        _, st, ctl, code = candidate
        found.append((f'{label}#RAW@{c:#x}', st, ctl, code))
    return found


LIQUID_ARC = b'\0\5\2'
LIQUID_ENTRY = struct.Struct('<IQQQB')
LIQUID_SHADER = struct.Struct('<IIQQIII')
LIQUID_SHADER_MAGIC = b'\x60\x56\xbe\xcd'


def liquid_index(path):
    """Recognize a Liquid Engine index by its header, exact record count and companion files."""
    if not path.endswith('.idx'): return None
    stem = path[:-4]
    if not (os.path.isfile(stem + '.str') and os.path.isfile(stem + '.dat')): return None
    with open(path, 'rb') as f: header = f.read(11)
    if len(header) != 11 or header[:3] != LIQUID_ARC: return None
    count, reserved = struct.unpack_from('<II', header, 3)
    return count if not reserved and os.path.getsize(path) == 11 + LIQUID_ENTRY.size * count else None


def liquid_names(data, header, count, label):
    """Read the names keyed by the hashes in a companion .idx."""
    if data[:11] != header: red(f'{label}: header does not match the index')
    names, pos = {}, 11
    for _ in range(count):
        key, length = field(data, '<II', pos, label)
        pos += 8
        names[key] = span(data, pos, length, label).decode('utf-8', 'replace')
        pos += length
    if pos != len(data) or len(names) != count: red(f'{label}: invalid name table for {count} entries')
    return names


def liquid_shaders(path, rel, count):
    """Read Liquid Engine shader members, identified by their decoded header.

    The index gives each member's hash, stored and decoded sizes, offset and zstd flag.
    A shader member holds one NVN code area and control section, followed by its HLSL includes.
    """
    zstd = zstd_mod()
    stem, label = path[:-4], '/' + rel[:-4]
    with open(path, 'rb') as f: header, index = f.read(11), f.read()
    with open(stem + '.str', 'rb') as f: names = liquid_names(f.read(), header, count, label + '.str')
    size = os.path.getsize(stem + '.dat')
    found = []
    with open(stem + '.dat', 'rb') as f:
        for key, stored, length, offset, packed in LIQUID_ENTRY.iter_unpack(index):
            where = f'{label}.dat/{names.get(key, f"{key:08x}")}'
            if offset + stored > size or packed > 1 or (not packed and stored != length):
                red(f'{where}: invalid archive member range, length, or compression flag')
            if length < LIQUID_SHADER.size: continue
            f.seek(offset)
            head = f.read(min(stored, ZSTD_FIRST_BLOCK if packed else 4))
            if packed:
                try: head = zstd.ZstdDecompressor().decompress(head, max_length=4)
                except zstd.ZstdError as e: red(f'{where}: {e}')
            if len(head) != 4: red(f'{where}: truncated archive member')
            if head != LIQUID_SHADER_MAGIC: continue
            f.seek(offset)
            data = f.read(stored)
            if packed: data = nested_zstd(data, where, length)
            if len(data) != length: red(f'{where}: decoded {len(data)} bytes, expected {length}')
            _, version, _, _, total, code_len, ctl_len = LIQUID_SHADER.unpack_from(data)
            if version != 4 or total != code_len + ctl_len + 8:
                red(f'{where}: invalid Liquid shader header (version {version})')
            code = span(data, LIQUID_SHADER.size, code_len, where)
            ctl = span(data, LIQUID_SHADER.size + code_len, ctl_len, where)
            stage = glslc_stage(ctl, code)
            reason = check(where, stage, ctl, code) if stage else 'no stage'
            if reason: red(f'{where}: not a shader: {reason}')
            found.append((f'{where}#LIQUID@{LIQUID_SHADER.size:#x}', stage, ctl, code))
    return found


DATNX = b'DATNX'   # job tag: TT Games / Double Eleven hash-indexed .DATNX archives (datnx.py, lzham.py)
def datnx_jobs(files, parts=64):
    import datnx, lzham
    found, consumed, jobs, need_lzham = [], set(), [], False
    for path, rel in files:
        if not path.lower().endswith('.datnx'): continue
        try: entries = datnx.entries(path)
        except (ValueError, OSError, struct.error) as e:
            jobs.append((path, rel, (DATNX, None, str(e)))); consumed.add(path); continue
        if entries is None: continue
        consumed.add(path); found.append((path, rel, entries))
        if not need_lzham and any(e[4] == datnx.FLAG_LZHAM for e in entries): need_lzham = True
    if need_lzham:
        try: lzham.load()
        except ValueError as e:
            return [(path, rel, (DATNX, None, str(e))) for path, rel, _ in found] + jobs, consumed
    step = max(sum(max(e[3], 1) for _, _, entries in found for e in entries) // parts, 1)
    for path, rel, entries in found:
        batch, size = [], 0
        for entry in entries:
            batch.append(entry); size += max(entry[3], 1)
            if size >= step: jobs.append((path, rel, (DATNX, tuple(batch)))); batch, size = [], 0
        if batch: jobs.append((path, rel, (DATNX, tuple(batch))))
    return jobs, consumed


def datnx_shaders(path, rel, entries, out):
    import datnx
    with open(path, 'rb') as f:
        for entry in entries:
            label = f'/{rel}#{entry[0]}'
            try: data = datnx.read(f, entry)
            except (ValueError, OSError) as e: red(f'{label}: {e}')
            out.extend(ttdat_programs(data, label, strict=False))


LSPK = b'LSPK'   # job tag: Larian's footer-indexed packages (lspk.py)
def lspk_jobs(files, parts=64):
    """Larian packages: read the indices, then only BSHD members. Other assets and numbered sound/video continuations need no whole-file scan."""
    import lspk
    found, consumed, errors = [], set(), []
    for p, r in files:
        if p in consumed or not p.lower().endswith('.pak'): continue
        try: package = lspk.package(p)
        except (ValueError, OSError, struct.error) as e:
            errors.append((p, r, (LSPK, None, str(e)))); consumed.add(p); continue
        if package is None: continue
        paths, entries = package; consumed.update(paths)
        found.append((p, r, [e for e in entries if e[0].lower().endswith('.bshd')]))
    jobs, step = errors, max(sum(e[3] for _, _, es in found for e in es) // parts, 1)
    for p, r, entries in found:
        cur, size = [], 0
        for e in entries:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, (LSPK, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (LSPK, tuple(cur))))
    return jobs, consumed

def bshd_shaders(data, label):
    """Larian's per-program BSHD records: NX stages are GLSLC outputs; the same archives also carry other platforms' compiled stages."""
    import lspk
    out = []
    for stage, program in lspk.bshd_sections(data, label):
        if program[:4] != b'\x91\x68\x86\x19': continue
        expected = {1: 'vs', 3: 'ps', 4: 'cs'}.get(stage)
        stages = glslc_shaders(program, label, need=True)
        if len(stages) != 1 or stages[0][1] != expected: red(f'{label}: BSHD stage {stage} disagrees with its GLSLC program')
        _, st, ctl, code = stages[0]
        out.append((f'{label}#BSHD#var', st, ctl, code))
    return out

def lspk_shaders(entries, rel, out):
    import lspk
    for e in entries: out.extend(bshd_shaders(lspk.read(e), f'/{rel}/{e[0]}'))

D3CPK = b'D3CPK'   # job tag of a Diablo III package's sub-block range (d3cpk_jobs)
def d3cpk_jobs(files, parts=64):
    """Diablo III's console packages (d3cpk.py; .cpk like CRI's, another format) in sub-block ranges of about equal physical size: Diablo III: Eternal Collection 2.7.7 has 37, 16 GB.
    → ([(path, rel, (D3CPK, start_sub, end_sub)), …], the package paths)"""
    import d3cpk
    ds, taken = [], set()
    for p, r in files:
        if not p.lower().endswith('.cpk'): continue
        with open(p, 'rb') as f: h = f.read(d3cpk.HEAD_V7)
        if not d3cpk.is_d3cpk(h): continue
        taken.add(p)
        try: hdr = d3cpk.parse_header(h, os.path.getsize(p))
        except d3cpk.Error as e:
            print(f'[RED] /{r}: {e}; its shaders are left out', flush=True)
            continue
        if hdr.n_subblocks: ds.append((p, r, hdr.n_subblocks, hdr.subblock_size))
    byte_step = max(sum(n * sub for _, _, n, sub in ds) // parts, 1 << 24)
    jobs = []
    for p, r, n, sub in ds:
        step = max(1, byte_step // sub)
        jobs.extend((p, r, (D3CPK, a, min(a + step, n))) for a in range(0, n, step))
    return jobs, taken

def d3cpk_shaders(path, rel, k0, k1, out):
    """A sub-block range [k0, k1) of a Diablo III package (d3cpk_jobs): decodes each physical sub-block through its header and table-3 logical offsets (d3cpk.py, including cut
    sub-block streams and 0x8000 XOR-scrambled records), stitches decoded bytes across sub-block and job boundaries, and extracts every control section (0x760..0x880 bytes) directly
    followed by its code area (control +0x704 bytes). Each is a program of one stage (separable_pairs). A control section whose code area is missing or invalid is named in a red line."""
    import d3cpk
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            hdr = d3cpk.parse_header(f.read(d3cpk.HEAD_V7), size)
            offs = d3cpk.read_subblock_offsets(f, hdr)
            k1 = min(k1, hdr.n_subblocks)
            if k0 >= k1: return
            limit = offs[k1]
            buf = bytearray()
            buf_log = offs[k0]
            scan_pos = 0
            lost = []
            mlen = len(CTL_MAGIC)

            def drain(*, final=False):
                nonlocal buf_log, scan_pos
                while True:
                    max_start = min(len(buf), limit - buf_log)
                    if scan_pos >= max_start: break
                    c = buf.find(CTL_MAGIC, scan_pos, min(len(buf), max_start + mlen - 1))
                    if c < 0:
                        scan_pos = max_start if final else max(scan_pos, min(max_start, len(buf) - (mlen - 1)))
                        break
                    if c + 0x708 > len(buf):
                        if final: scan_pos = c + mlen; continue
                        scan_pos = c; break
                    n, k = struct.unpack_from('<I', buf, c + 0x20)[0], struct.unpack_from('<I', buf, c + 0x704)[0]
                    if not 0x760 <= n <= 0x880 or not 0 < k < (1 << 24):   # the magic in other data
                        scan_pos = c + mlen; continue
                    label = f'/{rel}#D3@{buf_log + c:#x}'
                    if c + n + 4 <= len(buf):
                        code4 = bytes(buf[c + n:c + n + 4])
                        maybe_cs = n >= 0x754 and all(struct.unpack_from('<3I', buf, c + 0x748))
                        if code4 not in (GFX_MAGIC, CS_MAGIC) and not maybe_cs:
                            lost.append(label); scan_pos = c + mlen; continue
                    if c + n + k > len(buf):
                        if not final and buf_log + c + n + k <= hdr.total_size:
                            scan_pos = c; break
                        lost.append(label); scan_pos = c + mlen; continue
                    ctl, code = bytes(buf[c:c + n]), bytes(buf[c + n:c + n + k])
                    st = glslc_stage(ctl, code)
                    if st and not check(label, st, ctl, code):
                        out.append((label, st, ctl, code)); scan_pos = c + n + k
                    else:
                        lost.append(label); scan_pos = c + mlen
                if scan_pos > 0:
                    del buf[:scan_pos]; buf_log += scan_pos; scan_pos = 0

            for _, _, chunk in d3cpk.iter_subblocks(f, hdr, offs, k0, k1):
                buf += chunk
                drain(final=False)
            if buf_log < limit and k1 < hdr.n_subblocks:
                for _, _, chunk in d3cpk.iter_subblocks(f, hdr, offs, k1, hdr.n_subblocks):
                    buf += chunk
                    drain(final=False)
                    if buf_log >= limit: break
            drain(final=True)
    except d3cpk.Error as e:
        print(f'[RED] /{rel} sub-blocks {k0}..{k1}: {e}; its shaders are left out', flush=True)
        return
    if lost: print(f'[RED] /{rel} sub-blocks {k0}..{k1}: {len(lost)} control section(s) not followed by their code area, left out (first: {lost[0]})', flush=True)

CASC = 'CASC'   # job tag of a range of one CASC archive's files (casc_jobs)
def casc_jobs(files, parts=64):
    """Blizzard's CASC as Diablo II: Resurrected ships it (casc.py: archives <chunk>-<archive>.data listed by text manifests, 8.4 GB in 1.0.34): the current build's files, by archive, in
    ranges of about equal stored length. → ([(archive path, rel, (CASC, ((file ID, archive, offset, stored, decoded, encoding), …))), …], the archives taken: they hold nothing a loose scan reads)"""
    import casc
    jobs, taken = [], set()
    for d in sorted({os.path.dirname(p) for p, _ in files if os.path.basename(p) == 'build_key.txt'}):
        if not casc.is_casc(d): continue
        rel_of = {p: r for p, r in files if os.path.dirname(p) == d}
        try: es = casc.files(d)
        except casc.Error as e: print(f'[RED] {d}: {e}; its archives are scanned as loose files', flush=True); continue
        by = collections.defaultdict(list)
        for e in es: by[os.path.join(d, e[1])].append(e)
        if lost := [a for a in by if a not in rel_of]: red(f'{d}: the manifest names archive {os.path.basename(lost[0])}, which the RomFS lacks')
        step = sum(e[3] for e in es) / parts
        for a in sorted(by):
            cur, size = [], 0
            for e in sorted(by[a], key=lambda e: e[2]):
                cur.append(e); size += e[3]
                if size >= step: jobs.append((a, rel_of[a], (CASC, tuple(cur)))); cur, size = [], 0
            if cur: jobs.append((a, rel_of[a], (CASC, tuple(cur))))
        taken |= {p for p in rel_of if p.endswith('.data')}
    return jobs, taken

def casc_shaders(path, rel, ents, out):
    """A range of one CASC archive's files (casc_jobs), each decoded and scanned like a loose file (Diablo II: Resurrected's shaders are SHAD containers, shad_shaders). Labels: /<folder>/<file ID>"""
    import casc
    with open(path, 'rb') as f:
        for e in ents:
            label = f'/{os.path.dirname(rel)}/{e[0]}'
            try: d = casc.read(f, e)
            except (casc.Error, zlib.error) as x: print(f'[RED] {label}: {x}; not scanned', flush=True); continue
            scan_blob(d, label, out)

SHAD = b'SHADSHAD'
SHAD_CHUNK = struct.Struct('<4s4sIIIII')   # tag, second tag, count, -1 or 0, header length, data start, length (the whole chunk's, header included)
def shad_shaders(d, label):
    """Diablo II: Resurrected's shader containers (data/hd/shaders/*.bin in its CASC, one stage each: 'vs_', 'ps_', 'cs_', 'hs_', 'ds_'). A tree of chunks (SHAD_CHUNK): SHAD holds TXT[ (the
    permutation option names), SYM[ (their symbols) and SHMD (tag SHMD, second word 0x2f); SHMD holds PRM[, a table of count u32 offsets from its data start, each to one BTCD chunk; a BTCD's
    data (from its header length, 0x24) is the record raw_shaders also finds in main: {u32 5, control length, code length + 0xc, code length, u32 4}, the code area, the control section.
    1.0.34: 162 files, 10,847 BTCD, 6,923 distinct shaders; every record's lengths add up to its chunk and control +0x704 is its code length. A chunk that does not fit its parent stops the file"""
    out = []
    def walk(at, end, depth):
        while at < end:
            if at + SHAD_CHUNK.size > end: red(f'{label}: chunk header at {at:#x} runs past {end:#x}')
            tag, _, cnt, _, hl, ds, size = SHAD_CHUNK.unpack_from(d, at)
            if not SHAD_CHUNK.size <= hl <= ds <= size or at + size > end: red(f'{label}: chunk {tag!r} at {at:#x} (header {hl:#x}, data {ds:#x}, length {size:#x}) does not fit {end:#x}')
            if tag == b'BTCD':
                sh = shad_record(d, at + hl, at + size)
                if sh is None: red(f'{label}: BTCD at {at:#x} does not hold a record of its length')
                (ctl, code), where = sh, f'{label}#SHAD@{at:#x}'
                st = glslc_stage(ctl, code)
                why = check(where, st, ctl, code) if st else 'no stage in the code area header'
                if why: red(f'{where}: {why}')
                out.append((where, st, ctl, code))
            elif tag == b'PRM[':
                if hl + 4 * cnt > ds: red(f'{label}: PRM[ at {at:#x}: {cnt} offsets do not fit before its data at {ds:#x}')
                for o in struct.unpack_from(f'<{cnt}I', d, at + hl): walk(at + ds + o, at + size, depth + 1)
            elif tag in (b'SHAD', b'SHMD'): walk(at + ds, at + size, depth + 1)
            at += size
            if tag == b'BTCD' and depth: return   # a PRM[ offset names one chunk
    walk(0, len(d), 0)
    return out

def shad_record(d, at, end):
    """Diablo II: Resurrected's shader record at d[at:end]: {u32 5, control length, code length + 0xc, code length, u32 4}, the code area, the control section → (control, code), or None
    when its words or lengths are not that (a BTCD's data, and the 10 records in main)"""
    if at + 0x14 > end: return None
    w = struct.unpack_from('<5I', d, at)
    if w[0] != 5 or w[4] != 4 or w[2] != w[3] + 0xc or at + 0x14 + w[3] + w[1] != end: return None
    return d[at + 0x14 + w[3]:end], d[at + 0x14:at + 0x14 + w[3]]

CRA = b'CRA.'
def boot_nros():
    """The NROs captured from a boot (DM_NRO_DIR, which the NSP script sets), sorted; none without it. The folder is escaped: it lies in the NSP folder, whose name often has
    brackets (`Game [id][v0]`), and glob would read them as a character class and find nothing"""
    d = os.environ.get('DM_NRO_DIR')
    return sorted(glob.glob(os.path.join(glob.escape(d), '*.nro'))) if d else []


def cra_jobs(files, parts=64):
    """Every file of Camelot's archive in ranges of about equal length (Mario Tennis Fever: the whole game in rom:/42, 8,671 files, 7.6 GB; cra.py). Its index is in the NRO the game decodes at run time,
    which DM_NRO_DIR holds (the NSP script's capture). → ([(path, rel, entries), …], the archive paths)"""
    jobs, arcs = [], set()
    for p, r in files:
        with open(p, 'rb') as f: h = f.read(4)
        if h != CRA: continue
        import cra
        idx = None
        for n in boot_nros():
            try: idx = cra.index(open(n, 'rb').read()); break
            except cra.Error: continue
        if idx is None: red(f'/{r}: a CRA archive, and no NRO in DM_NRO_DIR ({os.environ.get("DM_NRO_DIR")}) holds its file table')
        es = idx.files()
        step = sum(e[2] for e in es) / parts
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[2]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
        arcs.add(p)
    return jobs, arcs

def cra_shaders(path, rel, ents, out):
    """A range of a CRA archive's files, unscrambled and scanned like loose files; sound and movies (their magics: FSTM, EBML) are left out by their first block, as unscrambling is the slow part"""
    import cra
    with open(path, 'rb') as f:
        for e in ents:
            where = f'/{rel}/{e[1]}'
            try:
                if cra.head(f, e)[:4] in (b'FSTM', b'\x1aE\xdf\xa3'): continue
                d = cra.undo(cra.read(f, e))
            except cra.Error as x: red(f'{where}: {x}')
            scan_blob(d, where, out)

PDAT, PDAT_PMAP = b'PDAT', b'PMAP'
PDAT_ZSTD, PDAT_CTL, PDAT_SPAN = b'\x28\xb5\x2f\xfd', CTL_MAGIC + b'\xc9\0\0\0', 1 << 20   # a PMAP frame never takes up 1 MB (the largest of Kirby Air Riders' 27,299: 186 KB inflated); pdat_shaders stops if one does
ZSTD_FIRST_BLOCK = 0x21000   # a frame's header and whole first block (128 KB at most): zstd gives no output before it has the block

def pdat_jobs(files, parts=64):
    """The .dat archives of Kirby Air Riders' engine (phx; magic PDAT) in byte ranges of about equal length: 16.6 GB of records, each a flatbuffer whose tag is at +4, most of them one zstd frame
    each. → ([(path, rel, (PDAT, start, end)), …], the PDAT paths)"""
    ds = []
    for p, r in files:
        with open(p, 'rb') as f: h = f.read(4)
        if h == PDAT: ds.append((p, r, os.path.getsize(p)))
    step = max(sum(n for *_, n in ds) // parts, 1 << 24)
    return [(p, r, (PDAT, a, min(a + step, n))) for p, r, n in ds for a in range(0, n, step)], {p for p, _, _ in ds}

def pdat_shaders(path, rel, start, end, out):
    """A byte range of a PDAT archive (pdat_jobs). The catalog that lists the records (assets.cat, a PARC file of ID hashes) is not read: a record is found by what it is. A PMAP record is one
    shader program: its control sections (NVN2, 0xe0 to 0x128 bytes, their own length at +0x30) lie 8-aligned in the flatbuffer, each directly followed by its code area (control +0x44 bytes), as
    vertex + pixel (19,143 records), vertex + pixel + geometry (85) or one compute shader (8,071). A record too small to shrink is stored as it is, so control sections are looked for outside the frames too (one, compute)"""
    zstd = zstd_mod()
    with open(path, 'rb') as f:
        f.seek(start); d = f.read(end - start + PDAT_SPAN)
    def program(x, at, label):
        for m in re.finditer(re.escape(PDAT_CTL), x):
            c = m.start()
            if c & 7 or c + NVN2_KEY_CTL > len(x): continue
            nctl, ncode = struct.unpack_from('<I', x, c + 0x30)[0], struct.unpack_from('<I', x, c + 0x44)[0]
            if nctl < NVN2_KEY_CTL or c + nctl + ncode > len(x): red(f'{label}: the control section at {c:#x} runs past its record')
            ctl, code = x[c:c + nctl], x[c + nctl:c + nctl + ncode]
            st = nvn2_stage(ctl, code)
            if st is None or (why := check(label, st, ctl, code)): red(f'{label}: the shader at {c:#x} is not one: {why if st else "no stage"}')
            out.append((f'{label}@{at:#x}#var0', st, ctl, code))
    frames = []   # the frames' extents here, so a control section inside a stored literal of one is not read as a stored record
    p = d.find(PDAT_ZSTD, 0, end - start)
    while p >= 0:
        try:
            z = zstd.ZstdDecompressor(); head = z.decompress(d[p:p + ZSTD_FIRST_BLOCK], max_length=8)
        except zstd.ZstdError: head = b''   # the magic inside another frame's data
        if head[4:8] == PDAT_PMAP:
            z = zstd.ZstdDecompressor(); x = z.decompress(d[p:p + PDAT_SPAN])
            if not z.eof: red(f'/{rel}: the PMAP frame at {start + p:#x} is longer than {PDAT_SPAN:#x} bytes')
            frames.append((p, p + PDAT_SPAN - len(z.unused_data)))
            program(x, start + p, f'/{rel}#PMAP')
        p = d.find(PDAT_ZSTD, p + 4, end - start)
    for m in re.finditer(re.escape(PDAT_CTL), d[:end - start]):
        c = m.start()
        if not any(a <= c < b for a, b in frames):
            n = struct.unpack_from('<I', d, c + 0x30)[0] + struct.unpack_from('<I', d, c + 0x44)[0]
            program(d[c:c + n], start + c, f'/{rel}#PMAP')

ZIP = b'PK\x03\x04'
VZIP = b'VZIP'   # Star Fox's data.zip: a zip archive behind the engine's own 18 MB index (its "vfs.zip.c"), which zipfile reads through its central directory as any other
OCTANE_ZIP = b'PK\xff\xff'   # Avalanche Octane's indexed zip (Cars 3: Driven to Win): {PK\xff\xff, u32 count, count * {u32 hash, u32 offset}} before a standard zip stream
OCTANE_SHADER_EXTS = ('.vp', '.fp', '.cp', '.gp', '.tp', '.ep')
VC_ZIP = b'VC_ZIP'
VIPER_GLSLC = b'\x91\x68\x86\x19'
VIPER_CHUNK = 0x10000

def viper_zip_member(z, info):
    """A member of Star Fox's data.zip (its engine's vfs.zip.c): the central directory calls it stored, but a member whose size on disk differs from its file size is a chain of 64 KB chunks,
    each a u32 length and an LZ4 block of that length, compressed against the previous chunk's output as its dictionary (a chunk whose length equals what is left is stored raw).
    The CRC the directory keeps is the decoded data's, so zipfile's own read stops on it; 114,154 members, 33 GB, all check"""
    z.fp.seek(info.header_offset); h = z.fp.read(30)
    if h[:4] != ZIP: red(f'{z.filename or "zip"}/{info.filename}: no local header at {info.header_offset:#x}')
    nlen, xlen = struct.unpack_from('<HH', h, 26)
    z.fp.seek(info.header_offset + 30 + nlen + xlen); d = z.fp.read(info.compress_size); u = info.file_size
    out, off = bytearray(), 0
    while off + 4 <= len(d) and len(out) < u:
        n = struct.unpack_from('<I', d, off)[0]; off += 4; want = min(VIPER_CHUNK, u - len(out))
        if not 0 < n <= len(d) - off: red(f'{info.filename}: LZ4 chunk of {n} bytes at {off - 4:#x} runs past the member ({len(d)} bytes)')
        if n == want: out += d[off:off + n]
        else:
            try: out += lz4_block(d[off:off + n], want, dictionary=bytes(out[-VIPER_CHUNK:]) if out else None)
            except ValueError as e: red(f'{info.filename}: LZ4 chunk at {off - 4:#x}: {e}')
        off += n
    if off != len(d) or len(out) != u: red(f'{info.filename}: the LZ4 chunks make {len(out)} of {u} bytes from {off} of {len(d)}')
    if zlib.crc32(out) & 0xFFFFFFFF != info.CRC: red(f'{info.filename}: CRC mismatch after the LZ4 chunks')
    return bytes(out)

def local_zip_member(z, info):
    """A member whose local header spells its name with backslashes or different case where the central directory has slashes (CryEngine's .pak files in Crysis 2 and 3 Remastered:
    'config\\CVarGroups\\sys_spec_Full.cfg' against 'config/CVarGroups/sys_spec_Full.cfg'), which zipfile refuses as a name mismatch, or an Oodle-compressed member
    (method 15, Kingdom Come: Deliverance): read from the local header with the same checks zipfile makes otherwise (the names equal once separators and case are normalized,
    stored, Deflate or Oodle, the size and the CRC)"""
    if info.flag_bits & 1: red(f'{info.filename}: encrypted member')
    z.fp.seek(info.header_offset); h = z.fp.read(30)
    if len(h) < 30 or h[:4] != ZIP: red(f'{z.filename or "zip"}/{info.filename}: no local header at {info.header_offset:#x}')
    flags, method = struct.unpack_from('<HH', h, 6)
    if method != info.compress_type: red(f'{info.filename}: local header compression method {method} differs from directory {info.compress_type}')
    nlen, xlen = struct.unpack_from('<HH', h, 26)
    local = z.fp.read(nlen)
    if len(local) != nlen: red(f'{info.filename}: truncated local header name')
    try: local_name = local.decode('utf-8' if flags & 0x800 else (getattr(z, 'metadata_encoding', None) or 'cp437'))
    except UnicodeDecodeError: red(f'{info.filename}: undecodable local header name {local!r}')
    if local_name.replace('\\', '/').lower() != info.orig_filename.replace('\\', '/').lower():
        red(f'{info.filename}: the local header names {local!r}')
    z.fp.seek(info.header_offset + 30 + nlen + xlen); d = z.fp.read(info.compress_size)
    # CryEngine also marks empty placeholders as Deflate or Oodle without storing a stream.
    if info.compress_type in (8, 15) and info.compress_size == info.file_size == 0: out = b''
    elif info.compress_type == 0: out = d[:info.file_size]
    elif info.compress_type == 8:
        dec = zlib.decompressobj(-15)
        try: out = dec.decompress(d, info.file_size + 1)
        except zlib.error as e: red(f'{info.filename}: invalid Deflate stream ({e})')
        if not dec.eof: red(f'{info.filename}: incomplete or oversized Deflate stream')
    elif info.compress_type == 15:
        out = oodle(d, info.file_size)
    else: red(f'{info.filename}: compression method {info.compress_type}, not stored, Deflate or Oodle')
    if len(out) != info.file_size or zlib.crc32(out) & 0xFFFFFFFF != info.CRC: red(f'{info.filename}: {len(out)} of {info.file_size} bytes, or a CRC mismatch, from the local header')
    return out

class _OodleZip:
    """Minimal central-directory reader for ZIP archives that Python's zipfile rejects for extract_version 6.4 (Saber's Oodle-compressed CryEngine .pak files, method 15)."""
    def __init__(self, fp, infos):
        self.fp = fp
        self.filename = getattr(fp, 'name', None)
        self.metadata_encoding = None
        self._infos = infos
        self._by_name = {i.filename: i for i in infos}
    def infolist(self): return self._infos
    def getinfo(self, name): return self._by_name[name]
    def read(self, name): return local_zip_member(self, self.getinfo(name) if isinstance(name, str) else name)
    def open(self, name):
        import io
        return io.BytesIO(self.read(name))
    def __enter__(self): return self
    def __exit__(self, *_): pass

def _parse_oodle_zip(source):
    import zipfile
    source.seek(0, 2); sz = source.tell()
    tail_sz = min(sz, 65557)
    source.seek(sz - tail_sz); tail = source.read(tail_sz)
    eocd = tail.rfind(b'PK\x05\x06')
    if eocd < 0 or eocd + 22 > len(tail): raise zipfile.BadZipFile('missing ZIP end-of-central-directory')
    _, _, _, n_tot, cd_sz, cd_off = struct.unpack_from('<HHHHII', tail, eocd + 4)
    if n_tot == 0xffff or cd_sz == 0xffffffff or cd_off == 0xffffffff:
        loc = eocd - 20
        if loc < 0 or tail[loc:loc + 4] != b'PK\x06\x07': raise zipfile.BadZipFile('missing ZIP64 locator')
        z64_off, = struct.unpack_from('<Q', tail, loc + 8)
        source.seek(z64_off); z64 = source.read(56)
        if len(z64) < 56 or z64[:4] != b'PK\x06\x06': raise zipfile.BadZipFile('missing ZIP64 end-of-central-directory')
        _, _, _, n_tot, cd_sz, cd_off = struct.unpack_from('<QQQQQQ', z64, 16)
    if cd_off + cd_sz > sz: raise zipfile.BadZipFile('central directory runs past end of file')
    source.seek(cd_off); cd = source.read(cd_sz)
    infos, off = [], 0
    for _ in range(n_tot):
        if off + 46 > len(cd) or cd[off:off + 4] != b'PK\x01\x02': raise zipfile.BadZipFile('truncated central directory entry')
        _, vext, flags, method, _, _, crc, csz, usz, nlen, xlen, clen, _, _, _, lhoff = struct.unpack_from('<HHHHHHIIIHHHHHII', cd, off + 4)
        if vext > 64: raise NotImplementedError(f'zip file version {vext / 10:.1f}')
        if off + 46 + nlen + xlen + clen > len(cd): raise zipfile.BadZipFile('truncated central directory entry')
        raw_name = cd[off + 46:off + 46 + nlen]
        extra = cd[off + 46 + nlen:off + 46 + nlen + xlen]
        off += 46 + nlen + xlen + clen
        if 0xffffffff in (csz, usz, lhoff):
            eo = 0
            while eo + 4 <= len(extra):
                eid, esz = struct.unpack_from('<HH', extra, eo); eo += 4
                if eid == 0x0001:
                    vals = extra[eo:eo + esz]; vo = 0
                    if usz == 0xffffffff and vo + 8 <= len(vals): usz, = struct.unpack_from('<Q', vals, vo); vo += 8
                    if csz == 0xffffffff and vo + 8 <= len(vals): csz, = struct.unpack_from('<Q', vals, vo); vo += 8
                    if lhoff == 0xffffffff and vo + 8 <= len(vals): lhoff, = struct.unpack_from('<Q', vals, vo); vo += 8
                    break
                eo += esz
        name = raw_name.decode('utf-8' if flags & 0x800 else 'cp437')
        info = zipfile.ZipInfo(name)
        info.orig_filename = name
        info.flag_bits = flags
        info.compress_type = method
        info.CRC = crc
        info.compress_size = csz
        info.file_size = usz
        info.header_offset = lhoff
        infos.append(info)
    return _OodleZip(source, infos)

def open_zip(source):
    import zipfile
    try: return zipfile.ZipFile(source)
    except NotImplementedError as e:
        if 'zip file version 6.4' not in str(e): raise
        return _parse_oodle_zip(source)

def zip_member(z, name, viper):
    """Standard ZIP reads use the member's original size and verify its CRC, including Saber's stored members with alignment padding and Oodle method-15 members."""
    import zipfile
    info = z.getinfo(name)
    if viper and info.compress_type == 0 and info.compress_size != info.file_size: return viper_zip_member(z, info)
    if isinstance(z, _OodleZip) or info.compress_type == 15: return local_zip_member(z, info)
    try: return z.read(info)
    except zipfile.BadZipFile as e:
        if 'File name in directory' not in str(e): raise
        return local_zip_member(z, info)

def saber_sdc_blocks(d, label, combined):
    """Saber's Switch caches use either a dated, single-stream header or an index followed by consecutive zlib streams."""
    first, second, third = field(d, '<3I', 0, label)
    if combined:
        if first != 20230112 or second != len(d) - 12 or not 0 < third <= 1 << 30:
            red(f'{label}: invalid combined shader cache header')
        streams = [(12, second, third)]
    else:
        data = len(d) - third
        if not 16 <= data <= len(d) or not 0 < first <= (data - 16) // 8:
            red(f'{label}: invalid indexed shader cache header')
        streams, at, index_count, offset = [], 16, 0, data
        for i in range(first):
            size, entries = field(d, '<2I', at, label)
            at += 8
            if at + entries * 12 > data or not 0 < size <= len(d) - offset:
                red(f'{label}: invalid shader cache block {i}')
            # Equal hashes can carry different suffixes. Each index entry is
            # hash, decoded size, suffix length, then that many bytes.
            for _ in range(entries):
                at += 12 + field(d, '<I', at + 8, label)[0]
                if at > data: red(f'{label}: invalid shader cache block {i}')
            streams.append((offset, size, None))
            index_count += entries
            offset += size
        if at != data or index_count != second or offset != len(d):
            red(f'{label}: shader cache block sizes do not fill the file')
    for offset, size, expected in streams:
        where = f'{label} block at {offset:#x}'
        budget = expected if expected is not None else min(1 << 30, max(1 << 20, 256 * size))
        decoder = zlib.decompressobj()
        try:
            body = decoder.decompress(d[offset:offset + size], budget + 1)
        except zlib.error as e:
            red(f'{where}: invalid zlib stream ({e})')
        if not decoder.eof or decoder.unused_data or len(body) > budget or (expected is not None and len(body) != expected):
            red(f'{where}: zlib stream does not match its declared or bounded size')
        yield offset, body

def saber_sdc_kind(name):
    """Return 'combined' or 'indexed' for Saber's Switch / Switch 2 shader caches, or None."""
    base = name.replace('\\', '/').rsplit('/', 1)[-1].lower()
    if base in ('shadercachenx.sdc', 'shadercacheounce.sdc'):
        return 'combined'
    if base.startswith(('common_nx64_', 'nx64_', 'common_ounce64_', 'ounce64_')) and base.endswith('.sdc'):
        return 'indexed'
    return None

def saber_sdc_shaders(d, label, combined):
    """Byte-packed stages. Four u64s before the NVN/NVN2 control give control offset (0x20), control length, code length and code offset."""
    out = []
    for block, body in saber_sdc_blocks(d, label, combined):
        end = 0
        for magic in re.finditer(re.escape(CTL_MAGIC), body):
            c = magic.start()
            if c < end + 0x20 or field(body, '<Q', c - 0x20, label)[0] != 0x20: continue
            where = f'{label}#SDC@{block:#x}:{c - 0x20:#x}'
            nctl, ncode, pcode = field(body, '<3Q', c - 0x18, where)
            is_nvn2 = c + NVN2_KEY_CTL <= len(body) and nvn2_ctl(body[c:c + NVN2_KEY_CTL])
            min_ctl = NVN2_KEY_CTL if is_nvn2 else 0x754
            if nctl < min_ctl or pcode != 0x20 + nctl or not ncode:
                red(f'{where}: invalid shader record lengths')
            ctl = span(body, c, nctl, where)
            code = span(body, c + nctl, ncode, where)
            st = nvn2_stage(ctl, code) if is_nvn2 else glslc_stage(ctl, code)
            why = check(where, st, ctl, code) if st else 'unknown stage'
            if why: red(f'{where}: {why}')
            out.append((where, st, ctl, code))
            end = c + nctl + ncode
    if not out: red(f'{label}: no NVN shader records in the cache')
    return out

def viper_shader(d, label):
    """Star Fox's shader binaries (its engine's _vrender_shader_binary_t, one per data.zip member): the GLSLC output magic, u32 code length, u32 control length, u32 0, a 64-bit hash, then the
    code area and the NVN2 control section (version 0xc9), nothing else: 2,828 members, 1,480 vertex, 1,300 pixel, 48 compute. One stage each, paired at draw time (separable_pairs).
    → [(key, stage, control, code)], or None when d is not one (another file that starts with the magic is read as before)"""
    if len(d) < 0x18 + NVN2_KEY_CTL or d[:4] != VIPER_GLSLC: return None
    ncode, nctl = struct.unpack_from('<II', d, 4)
    if 0x18 + ncode + nctl != len(d) or not ncode or not nctl: return None
    code, ctl = d[0x18:0x18 + ncode], d[0x18 + ncode:]
    if not nvn2_ctl(ctl): return None
    st = nvn2_stage(ctl, code)
    if not st: red(f'{label}: a shader binary of no known stage (control +0x56 {ctl[0x56] if len(ctl) > 0x56 else None}, code {code[:4].hex()})')
    if why := check(label, st, ctl, code): red(f'{label} ({st}): {why}')
    return [(f'{label}#VIPER', st, ctl, code)]

CIVBSF = b'CIVBSF\0\0'

def civbsf_shaders(d, label):
    """Firaxis's shader library: +0x20 the shader table, +0x68 its count. Revision 0x1118 (Civilization VI 1.2.19) has 0x48-byte entries; +8 points to four
    {u64 offset, u32 size, u32 platform} descriptors, platform 3 holding NVBC: an 0x28-byte header, GLSLC output and reflection. Its header's +8 / +0x10 are their lengths;
    the two saved pointers are unrelated runtime addresses. All 539 records decode as one stage each (488 distinct keys). Revision 0x1218 has 0x50-byte entries;
    each entry's +8 points to {u64 data offset, u64 size}; +0 may instead point to platform metadata (Sony pragmas), not the shader.
    The data is {u32 0xff00ff00, code length, control length, flags}, then code and control. Civilization VII 1.5.0.1's
    ShaderAutoGen_Linux_NVN_FinalRelease.bs has 801 records (481 keys): 357 vertex, 343 pixel, 101 compute. Fifteen controls carry bytes beyond their own +0x20 length,
    so the enclosing record's lengths delimit them. Other sections describe effects and resources; their stage-pair relation is not established, so these remain single stages."""
    where = f'{label} CIVBSF'
    span(d, 0, 0x90, where)
    version, = field(d, '<I', 8, where)
    stride = {0x1118: 0x48, 0x1218: 0x50}.get(version)
    if stride is None: red(f'{where}: unknown revision {version:#x}')
    size, = field(d, '<I', 0xc, where)
    if size != len(d): red(f'{where}: file size {size:#x} does not match {len(d):#x} bytes')
    table, = field(d, '<Q', 0x20, where)
    count, = field(d, '<I', 0x68, where)
    if table < 0x90: red(f'{where}: shader table overlaps the header')
    span(d, table, count * stride, f'{where} shader table')
    out = []
    for i in range(count):
        entry = table + i * stride; source = f'{where} shader {i}'
        descriptor, = field(d, '<Q', entry + 8, source)
        if version == 0x1118:
            span(d, descriptor, 0x40, f'{source} platform descriptors')
            for platform in range(4):
                offset, length, kind = field(d, '<QII', descriptor + platform * 16, source)
                if kind != platform: red(f'{source}: platform descriptor {platform} has kind {kind}')
                payload = span(d, offset, length, f'{source} platform {platform} data')
                if platform != 3: continue
                span(payload, 0, 0x28, f'{source} NVBC')
                if payload[:8] != b'NVBC\0\0\0\0': red(f'{source}: unknown NVBC tag')
                nout, nrefl = field(payload, '<QQ', 8, source)
                if 0x28 + nout + nrefl != length: red(f'{source}: NVBC output and reflection lengths do not match the data size')
                output = payload[0x28:0x28 + nout]
                if output[:4] != b'\x91\x68\x86\x19' or glslc_layout(output, 0)[0] != nout: red(f'{source}: invalid NVBC GLSLC output length or tag')
                out.extend(glslc_shaders(output, f'{label}#CIVBSF@{entry:#x}'))
            continue
        offset, length = field(d, '<QQ', descriptor, f'{source} descriptor')
        payload = span(d, offset, length, f'{source} data')
        tag, ncode, nctl, _ = field(payload, '<4I', 0, source)
        if tag != 0xff00ff00: red(f'{source}: unknown data tag {tag:#x}')
        if 16 + ncode + nctl != length: red(f'{source}: code and control lengths do not match the data size')
        code, ctl = payload[16:16 + ncode], payload[16 + ncode:]
        st = glslc_stage(ctl, code)
        why = check(source, st, ctl, code) if st else 'unknown shader stage'
        if why: red(f'{source}: {why}')
        out.append((f'{label}#CIVBSF@{entry:#x}', st, ctl, code))
    return out

def octane_shader(d, label):
    """Avalanche Octane's shader binary (.vp/.fp/.cp in PK\\xff\\xff shaders.zip, Cars 3: Driven to Win): u64 control length, NVN control section (0x98761234, +0x20 == length),
    and GPU code area (0x12345678 for graphics, headerless Maxwell for compute). Single-stage programs paired at draw time (separable_pairs)."""
    if len(d) < 0x768: return []
    nctl = struct.unpack_from('<Q', d, 0)[0]
    if nctl < 0x760 or 8 + nctl >= len(d) or d[8:12] != CTL_MAGIC: return []
    if struct.unpack_from('<I', d, 8 + 0x20)[0] != nctl: return []
    ctl, code = d[8:8 + nctl], d[8 + nctl:]
    st = glslc_stage(ctl, code)
    if st is None: red(f'{label}: Octane shader has an unknown stage')
    why = check(label, st, ctl, code)
    if why: red(f'{label} ({st}): {why}')
    return [(f'{label}#OCTANE', st, ctl, code)]

def zip_jobs(files, parts=64):
    """Every member of every zip archive in ranges of about equal length (Portal: the whole game in game.zip, 41,416 members, 4.6 GB inflated, Deflate or stored; its GLSLC outputs are the
    221 nxcontent/nvsb/*.nvsb files, but no name is relied on). → ([(path, rel, (ZIP, members)), …], the zip paths). An archive zipfile cannot read is scanned as one file, as before"""
    import zipfile
    zs, claimed = [], set()
    for p, r in files:
        with open(p, 'rb') as f: h = f.read(4)
        if h not in (ZIP, VZIP, OCTANE_ZIP): continue   # VZIP: Star Fox's data.zip; OCTANE_ZIP: Avalanche Octane's indexed zips
        try:
            with open(p, 'rb') as source, open_zip(source) as z:
                infos = [i for i in z.infolist() if not i.is_dir()]
                if h == OCTANE_ZIP:
                    claimed.add(p)
                    names = {i.filename for i in infos}
                    listed = set()
                    if 'shaderPrograms.list' in names:
                        listed = {s for s in z.read('shaderPrograms.list').decode('utf-8', 'replace').split('\0') if s}
                        missing = listed - names
                        if missing: red(f'/{r}/shaderPrograms.list: lists missing member(s) {sorted(missing)[:3]}')
                    entries = [(i.filename, i.file_size) for i in infos if i.filename in listed or i.filename.lower().endswith(OCTANE_SHADER_EXTS)]
                    if not entries: continue
                else:
                    entries = [(i.filename, i.file_size) for i in infos]
                zs.append((p, r, entries))
        except (zipfile.BadZipFile, OSError, ValueError) as e: print(f'[RED] /{r}: the zip cannot be read ({e}); scanned as one file', flush=True)
    # Saber's Switch / Switch 2 titles pack all shaders in .sdc caches inside .pak ZIPs while other
    # .pak ZIPs hold tens of gigabytes of textures (.pct) and geometry (.stg). When any ZIP holds a
    # Saber .sdc cache, claim all those ZIPs and schedule only their .sdc members.
    if any(saber_sdc_kind(nm) for _, _, es in zs for nm, _ in es):
        claimed |= {p for p, _, _ in zs}
        zs = [(p, r, [(nm, n) for nm, n in es if nm.lower().endswith('.sdc')]) for p, r, es in zs]
        zs = [(p, r, es) for p, r, es in zs if es]
    jobs, step = [], sum(n for _, _, es in zs for _, n in es) / parts
    for p, r, es in zs:
        cur, size = [], 0
        for nm, n in es:
            cur.append(nm); size += n
            if size >= step: jobs.append((p, r, (ZIP, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (ZIP, tuple(cur))))
    return jobs, claimed | {p for p, _, _ in zs}

def zip_shaders(path, rel, names, out):
    """A range of zip members (zip_jobs), each inflated and scanned like a loose file: scan_blob, then whole GLSLC outputs (Portal's .nvsb files: a 0x60-byte 'NVSB' header, then one
    GLSLC output of a vertex and a pixel shader)"""
    with open(path, 'rb') as source, open_zip(source) as z:
        source.seek(0)
        viper = source.read(4) == VZIP
        for nm in names:
            # CryEngine terrain tiles contain two dimensions and RGB pixels. Identify
            # them before inflating the body (Crysis 3 ships a short Canyon tile).
            if os.path.basename(rel).lower() == 'terraintexture.pak' and re.fullmatch(r'tile\d+_\d+\.raw', nm):
                info = z.getinfo(nm)
                if info.file_size > 8:
                    with z.open(info) as tile: width, height = struct.unpack('<II', tile.read(8))
                    if info.file_size == 8 + 3 * width * height: continue
            d = zip_member(z, nm, viper)
            label = f'/{rel}/{nm}'
            sdc = saber_sdc_kind(nm)
            if sdc is not None:
                out.extend(saber_sdc_shaders(d, label, combined=sdc == 'combined'))
                continue
            n = len(out)
            scan_blob(d, label, out)
            if len(out) == n and d[:4] != b'MSHD' and GLSLC_MAGIC in d: out.extend(glslc_shaders(d, label, need=False))

def vc_jobs(files, heads):
    roots = {os.path.dirname(p) for p, _ in files if os.path.basename(p) == '0A' and heads[p].startswith(visual_concepts.INDEX)}
    stores = [(p, r) for p, r in files if os.path.dirname(p) in roots and visual_concepts.STORE.fullmatch(os.path.basename(p))]
    step = 128 << 20
    jobs = []
    for p, r in stores:
        size = os.stat(p).st_size
        jobs.extend((p, r, (VC_ZIP, start, min(start + step, size))) for start in range(0, size, step))
    return jobs, {p for p, _ in stores}

def vc_oodle(comp, n):
    # The ZIP reader alone requests the game's legacy LZNA mode. Other Oodle blocks still use the default decoder contract.
    legacy_lzna = len(comp) >= 2 and comp[0] & 0x0f == 0x0c and comp[1] & 0x7f == 5
    return oodle(comp, n, legacy_lzna=legacy_lzna)

def pgdat_members(d, label):
    """A PlatinumGames DAT archive: 'DAT\\0', u32 file count, then the offsets of five tables: file offsets (u32 each), extensions (4 bytes each), names (u32 name length, then one name of that
    length each), file lengths (u32 each), a name hash map. Members may be DAT archives again. → [(name, data)], or None when the tables do not fit the data (another game's file that only starts
    with the same four bytes is then scanned as before)"""
    n, ot, et, nt, st = struct.unpack_from('<5I', d, 4)
    if not n: return []
    if max(ot + 4 * n, st + 4 * n, nt + 4) > len(d): return None
    offs, sizes, w = struct.unpack_from(f'<{n}I', d, ot), struct.unpack_from(f'<{n}I', d, st), struct.unpack_from('<I', d, nt)[0]
    if nt + 4 + w * n > len(d) or any(o + s > len(d) for o, s in zip(offs, sizes)): return None
    names = [d[nt + 4 + w * i:nt + 4 + w * (i + 1)].split(b'\0')[0].decode(errors='replace') for i in range(n)]
    return [(nm, d[o:o + s]) for nm, o, s in zip(names, offs, sizes)]

def pg_shader(d, label):
    """A PlatinumGames shader object (Bayonetta 3: 8,024 in root_000.pkz's shader*.dat and autoshadereff.dat): 'VSO\\0' / 'PSO\\0' / 'CSO\\0' / 'HSO\\0' / 'DSO\\0' (the stage), 4 version bytes
    (bytes 6 and 7: the GPU code version, 1.9 to 1.16, which the engine checks against the driver's, main+0xd0da20), u32 control length, u32 control offset (0x18), u32 code length, u32 code offset; nothing else. One stage each: the engine binds its programs per stage,
    so they are paired as single-stage programs (separable_pairs)"""
    st = PG_STAGES[d[:4]]
    nctl, octl, ncode, ocode = struct.unpack_from('<4I', d, 8)
    if octl + nctl > len(d) or ocode + ncode > len(d): red(f'{label}: shader object sections out of bounds')
    ctl, code = d[octl:octl + nctl], d[ocode:ocode + ncode]
    why = check(label, st, ctl, code)
    if not why and st != 'cs' and sph_stage(code) != st: why = f'the SPH stage {sph_stage(code)} does not match the object\'s magic'
    if why: red(f'{label} ({st}): {why}')
    return [(f'{label}#PGSO', st, ctl, code)]

def pg_sized_shader(d, label):
    """PlatinumGames' binding-table form: u32 prefix length (including itself), bindings, u32 code length, code, u32 control length, control. NieR:Automata's 1,371 objects in five DATs
    all have a 0x88-byte prefix and 0x880 control bytes; keys match the objects passed to NVN at boot. Recognize the section boundaries and NVN magics, without relying on a title or filename."""
    if len(d) < 12: return []
    prefix = struct.unpack_from('<I', d)[0]
    if prefix < 4 or prefix & 3 or prefix + 8 > len(d): return []
    ncode = struct.unpack_from('<I', d, prefix)[0]
    codeoff, ctlsize = prefix + 4, prefix + 4 + ncode
    if ncode < 0x80 or ctlsize + 4 > len(d) or d[codeoff:codeoff + 4] not in (GFX_MAGIC, CS_MAGIC): return []
    nctl = struct.unpack_from('<I', d, ctlsize)[0]
    ctloff = ctlsize + 4
    if nctl < 0x760 or ctloff + nctl != len(d) or d[ctloff:ctloff + 4] != CTL_MAGIC: return []
    ctl, code = d[ctloff:], d[codeoff:ctlsize]
    st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code)
    if st is None: red(f'{label}: binding-table shader has an unknown SPH stage')
    why = check(label, st, ctl, code)
    if why: red(f'{label} ({st}): {why}')
    return [(f'{label}#PGSO', st, ctl, code)]

MTARC, MTSPK = b'ARC\0', b'SPK\0'
def _zlib_header(d, at=0):
    """Check the RFC 1950 zlib header at `at` for deflate, a window up to 32 KiB and valid FCHECK."""
    if at + 2 > len(d): return False
    b0, b1 = d[at], d[at + 1]
    return (b0 & 0x0f) == 8 and (b0 >> 4) <= 7 and ((b0 << 8) | b1) % 31 == 0

def mtarc_members(d, label):
    """Capcom's MT Framework archive: 'ARC\\0', u16 version, u16 entry count, then one entry per file. → (path, data) of each entry.
    Version 7: {char path[128 or 64] ('\\\\'-separated, no extension), u32 type hash, u32 stored length, u32 length in the low 29 bits (flags above), u32 offset}: 128 in The Great Ace
    Attorney Chronicles (447 '.arc' files under nativeNXx64), 64 in Ultra Street Fighter II.
    Version 9 (Resident Evil HD Remaster, 3,899 '.arc' files under nativeNXx64): {char path[64], u32 type hash, u32 stored length, u32 length, u32 flags (2 in every entry), u32 offset}:
    0x54 bytes, the first member at 0x8000. Every member is a zlib stream there, even when the stream is longer than or equal to the data (a 0x10-byte member stored in 0x18 bytes).
    The data is a zlib stream bounded to the declared length, or stored when the stored length equals the length and (for v9) it is not a complete zlib stream of that length"""
    import zlib
    ver, n = field(d, '<HH', 4, label)
    if ver not in (7, 9): red(f'{label}: ARC version {ver}: only versions 7 and 9 are known')
    if not n: return
    mask = 0x1fffffff if ver == 7 else 0xffffffff
    # Check every member against the end of its candidate directory and the archive;
    # the last member need not end at EOF. Version 7 does not name the width: prefer the established wide layout when both fit.
    def directory_rank(width, extra=0):
        step = width + 16 + extra
        table_end = 8 + n * step
        if table_end > len(d): return -1
        has_data = False
        for o in range(8, table_end, step):
            stored, size = struct.unpack_from('<2I', d, o + width + 4)
            offset, = struct.unpack_from('<I', d, o + width + 12 + extra)
            if not stored and not (size & mask) and not offset: continue  # an empty member needs no offset
            if offset < table_end or offset + stored > len(d): return -1
            has_data |= stored != 0
        return int(has_data)  # zero-filled padding can look like an all-empty directory
    if ver == 9:
        width, extra = 64, 4
        if directory_rank(width, extra) < 0: red(f'{label}: ARC v9 has no complete directory with in-bounds members')
    else:
        extra = 0
        wide = directory_rank(128)
        if wide == 1: width = 128
        else:
            short = directory_rank(64)
            if wide < 0 and short < 0: red(f'{label}: ARC v7 has no complete directory with in-bounds members')
            width = 128 if wide >= short else 64
    step = width + 16 + extra
    for i in range(n):
        o = 8 + i * step
        path = d[o:o + width].split(b'\0')[0].decode('latin-1')
        csz, usz = struct.unpack_from('<2I', d, o + width + 4); usz &= mask
        off, = struct.unpack_from('<I', d, o + width + 12 + extra)
        data = d[off:off + csz]
        if csz != usz:
            dec = zlib.decompressobj()
            try: data = dec.decompress(data, usz + 1)
            except zlib.error as e: red(f'{label}#{path}: invalid ARC zlib stream: {e}')
            if not dec.eof or len(data) != usz: red(f'{label}#{path}: incomplete ARC zlib stream or {len(data):#x} bytes, the entry says {usz:#x}')
        elif ver == 9 and _zlib_header(data):
            dec = zlib.decompressobj()
            try: inflated = dec.decompress(data, usz + 1)
            except zlib.error: inflated = None
            if inflated is not None and dec.eof and not dec.unused_data and len(inflated) == usz: data = inflated
        if len(data) != usz: red(f'{label}#{path}: {len(data):#x} bytes, the entry says {usz:#x}')
        yield path.replace('\\', '/'), data

def mtspk_headed(d, c):   # the 0x20-byte shader header of Resident Evil HD Remaster's packages, directly before the control section at c (mtspk_headed_shaders)
    if c < 0x28 or c + 0x708 > len(d): return False
    h, total, _, _, zero, nctl, ncode, nctl2 = struct.unpack_from('<4s7I', d, c - 0x20)
    return h == d[4:8] and zero == 0 and nctl >= 0x708 and nctl == nctl2 and total == nctl + ncode \
        and nctl == struct.unpack_from('<I', d, c + 0x20)[0] and ncode == struct.unpack_from('<I', d, c + 0x704)[0]

def mtspk_headed_shaders(d, label):
    """Resident Evil HD Remaster's shader packages (sc\\NX_64\\root, Title and Game, each the only member of sa/NX_64/<name>.arc, ARC version 9: 1,726, 56 and 17,322 shaders): every shader is a
    record of variable-length binding data, then a 0x20-byte header {u32 the package hash (SPK +4), u32 control + code length, u32, u32, u32 0, u32 control length, u32 code length, u32 control
    length}, then the control section (0x850 bytes on SDK 5) and directly after it the code area. The records are not back to back, so each control section is found by its magic and
    accepted only with that header in front of it; every control magic in the package must belong to one. Paired as single-stage programs (separable_pairs), as the other SPK forms"""
    out, c, end, n = [], d.find(CTL_MAGIC), 8, d.count(CTL_MAGIC)
    while c >= 0:
        if c < end + 0x20 or not mtspk_headed(d, c): red(f'{label} SPK: control section at {c:#x} without a shader header')
        nctl, ncode = struct.unpack_from('<2I', d, c - 0x0c)
        g = c + nctl
        if ncode < 0x34 or g + ncode > len(d) or d[g:g + 4] != GFX_MAGIC: red(f'{label} SPK: no graphics code area after the control at {c:#x}')
        ctl, code = d[c:g], d[g:g + ncode]
        st = sph_stage(code)
        why = check(label, st, ctl, code) if st else 'no stage in the SPH'
        if why: red(f'{label} SPK @{c:#x}: {why}')
        out.append((f'{label}#MTSPK@{c:#x}', st, ctl, code))
        end = g + ncode
        c = d.find(CTL_MAGIC, end)
    if len(out) != n: red(f'{label} SPK: {n} control magics, {len(out)} shaders read')
    return out

def mtspk_shaders(d, label):
    """MT Framework's shader package ('SPK\\0'; The Great Ace Attorney Chronicles keeps its only one, sc\\NX_64\\root, in sa/NX_64/root.arc): after the package's tables the shaders lie back to back to the
    end of the file (230 vertex shaders, then 230 pixel shaders), each a code area and a control section: code first there, control first in Ultra Street Fighter II. Each control section names its code
    length (+0x704), and every block must start where the previous one ended. The tables that say which vertex and pixel shaders the engine combines are not read, so the shaders are paired as
    single-stage programs (separable_pairs)"""
    out, end, c = [], None, d.find(CTL_MAGIC)
    if c < 0: red(f'{label} SPK: no shader control section')
    if mtspk_headed(d, c): return mtspk_headed_shaders(d, label)
    ncode, = field(d, '<I', c + 0x704, f'{label} SPK')
    # In a code-first package the next shader's code also follows this control. Its *own* code comes
    # before it at the declared distance. Once established, keep the order even if a later pair is damaged.
    control_first = c < ncode or d[c - ncode:c - ncode + 4] != GFX_MAGIC
    while c >= 0:
        if c + 0x708 > len(d) or d[c:c + 4] != CTL_MAGIC: red(f'{label} SPK: no complete control header at {c:#x}')
        nctl, ncode = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
        g = c + nctl if control_first else c - ncode
        start = c if control_first else g
        if nctl < 0x708 or g < 0 or c + nctl > len(d) or g + ncode > len(d) or d[g:g + 4] != GFX_MAGIC:
            red(f'{label} SPK: no matching graphics code area for control at {c:#x}')
        if end is not None and start != end: red(f'{label} SPK: noncontiguous shader at {start:#x} after {end:#x}')
        ctl, code = d[c:c + nctl], d[g:g + ncode]
        st = sph_stage(code)
        why = check(label, st, ctl, code) if st else 'no stage in the SPH'
        if why: red(f'{label} SPK @{start:#x}: {why}')
        out.append((f'{label}#MTSPK@{start:#x}', st, ctl, code))
        end = g + ncode if control_first else c + nctl
        if end == len(d): return out
        c = end if control_first else d.find(CTL_MAGIC, end)
    red(f'{label} SPK: last shader ends at {end}, before the end of the package')

def mtarc_shaders(d, label, out):
    for path, m in mtarc_members(d, label):
        if m[:4] == MTSPK: out.extend(mtspk_shaders(m, f'{label}#{path}'))

SCNE = b'SCNE'
LZ4_FRAME_MAGIC = bytes.fromhex('04224d18')   # the frame of HAL's other .cmp container (the ubin/ map data)
def bea_members(d, label):
    """NintendoWare Bezel Engine archive ('.bea', magic 'SCNE', a NintendoWare binary file of version 0x10100; Big Brain Academy: Brain vs. Brain keeps nearly all of RomFS in 603 of them):
    +0x20 u64 entry count, +0x28 u64 offset of the entry pointer array (u64 each), each pointing at a 0x30-byte 'ASST' entry {+0x10 u16 kind, u16 alignment shift, u32 stored length,
    u32 length, +0x20 u64 data offset, +0x28 u64 name offset (u16 length + the path)}. Every entry of the game's 7,665 is one zstd frame (kind 2, and 258 for the one sound project),
    even the two whose stored length equals their length, so the frame magic decides.
    Bezel Engine 2.9 (version 0x60000; Super Mario Party Jamboree's 949 archives, 127,203 entries) keeps the entries themselves at +0x28, back to back, each 0x48 bytes (its size is the u32 at
    'ASST' +4): an 8-byte type tag ('_G3DSHA', '_TEXDATA', …) at +0x1c and a 16-byte hash come before the data and name offsets, which are the last two u64 of the entry in both forms.
    → (path, data) of each entry"""
    n, arr = struct.unpack_from('<QQ', d, 0x20)
    inline = d[arr:arr + 4] == b'ASST'
    zstd, o = None, arr
    for i in range(n):
        if not inline: o = struct.unpack_from('<Q', d, arr + 8 * i)[0]
        if d[o:o + 4] != b'ASST': red(f'{label}: entry {i} @{o:#x} is not an ASST entry')
        size = struct.unpack_from('<I', d, o + 4)[0] if inline else 0x30
        csz, usz = struct.unpack_from('<II', d, o + 0x14)
        off, nm = struct.unpack_from('<QQ', d, o + size - 0x10)
        if inline: o += size
        path = d[nm + 2:nm + 2 + struct.unpack_from('<H', d, nm)[0]].decode('utf-8', 'replace')
        data = d[off:off + csz]
        if data[:4] == ZSTD_MAGIC:
            zstd = zstd or zstd_mod(); data = zstd.decompress(data)
        if len(data) != usz: red(f'{label}/{path}: {len(data):#x} bytes, the entry says {usz:#x}')
        yield path, data

FALCOM_PKA = bytes.fromhex('0dcff77f')   # PH3/Falcom deduplicated package archive ('.pka', magic 0x7ff7cf0d)
FALCOM_SKIP_EXT = ('.dds.phyre', '.dae.phyre', '.xml')   # textures, Collada meshes and asset manifests inside Falcom .pkg / .pka archives

def falcom_decompress(raw, usz, flags, where):
    """Decompress one Falcom .pkg / .pka entry: flags 0 = stored, 1 = raw LZ4 block, 0x10 = zstd frame.
    Returns bytes on success, None for an unknown storage flag (caller logs one [WARN] per archive), or red() on corrupt/oversized data."""
    if flags == 0:
        if len(raw) != usz: red(f'{where}: {len(raw):#x} stored bytes, the entry says {usz:#x}')
        return bytes(raw)
    if flags == 1:
        try: return lz4_block(raw, usz)
        except ValueError as e: red(f'{where}: {e}')
    if flags == 0x10:
        if raw[:4] != ZSTD_MAGIC: red(f'{where}: flags 0x10 entry does not start with a zstd frame')
        try: return zstd_block(raw, usz)
        except zstd_mod().ZstdError as e: red(f'{where}: invalid zstd frame ({e})')
    return None

def falcom_pkg(d):
    """Nihon Falcom's package ('.pkg', no magic). Layout: u32 0, u32 entry count n, n × 0x50-byte entries {+0 name (64 bytes NUL-padded), +0x40 u32 length, u32 stored length,
    u32 offset from file start, u32 flags}, then the data with the first entry starting right after the table (8 + 0x50 * n). Seen with flags 1 (LZ4 block, CLE Switch ports
    holding BNSH) and 0x10 (zstd, PH3/NISA Trails into Reverie 01008CB0156BC000: 213 loose .pkg files holding RYHP GLSLC shaders); flags 9 with stored length 0 = external data.
    → [(name, length, stored length, offset, flags)] when d matches the table invariants, else None."""
    if len(d) < 8 + 0x50: return None
    zero, n = struct.unpack_from('<II', d, 0)
    if zero or not n or n > (len(d) - 8) // 0x50: return None
    table_end = 8 + 0x50 * n
    if struct.unpack_from('<I', d, 8 + 0x48)[0] != table_end: return None   # checked before reading the table: plain files starting with u32 0 exit here
    es = []
    for o in range(8, table_end, 0x50):
        usz, csz, off, fl = struct.unpack_from('<4I', d, o + 0x40)
        if off > len(d) or csz > len(d) - off or (csz and off < table_end): return None
        es.append((bytes(d[o:o + 0x40]).split(b'\0', 1)[0].decode('utf-8', 'replace'), usz, csz, off, fl))
    return es

def falcom_pkg_shaders(d, entries, label, out):
    """Scan each non-skipped entry of a Falcom .pkg archive through scan_blob. Unknown flags with data are skipped with one [WARN] per package."""
    other = collections.Counter()
    for name, usz, csz, off, fl in entries:
        if not csz or name.lower().endswith(FALCOM_SKIP_EXT): continue
        entry_label = f'{label}/{name}'
        m = falcom_decompress(d[off:off + csz], usz, fl, entry_label)
        if m is None: other[fl] += 1; continue
        before = len(out)
        scan_blob(m, entry_label, out)
        if len(out) == before and m[:4] == GLSLC_MAGIC: out.extend(glslc_shaders(m, entry_label, need=False))
    if other:
        print(f'[WARN] {label}: {sum(other.values())} entries not read, their storage flags (' +
              ', '.join(f'{f:#x} × {n}' for f, n in sorted(other.items())) +
              ') are not ones this reader knows (0 = stored, 1 = LZ4, 0x10 = zstd)', flush=True)

def falcom_pka_index(path, label):
    """PH3/Falcom deduplicated package archive ('.pka', magic 0x7ff7cf0d; Trails into Reverie 01008CB0156BC000's 8.09 GB data/asset/nx/assets.pka holds 14,915 virtual .pkg
    files / 83,768 unique zstd blobs, 5,710 of them .fx*.phyre shader archives). Layout: magic u32, pkg_count u32, pkg_count × {char[32] pkg_name, u32 entry_count,
    entry_count × {char[64] name, u8[32] sha256}}, file_count u32, file_count × {u8[32] sha256, u64 offset, u32 csz, u32 usz, u32 flags}, then data blobs.
    Returns deduplicated non-skipped [(pkg_name, entry_name, offset, csz, usz, flags)] after validating all archive bounds."""
    with open(path, 'rb') as f:
        size = f.seek(0, 2); f.seek(0)
        if size < 12: red(f'{label}: PKA archive is shorter than its header ({size} bytes)')
        magic, pkg_count = struct.unpack('<4sI', f.read(8))
        if magic != FALCOM_PKA: red(f'{label}: PKA header magic {magic.hex()}, expected {FALCOM_PKA.hex()}')
        if pkg_count > (size - 12) // 36: red(f'{label}: PKA header lists {pkg_count} packages, more than fit in the archive')
        names = {}
        for i in range(pkg_count):
            hdr = f.read(36)
            if len(hdr) != 36: red(f'{label}: PKA package {i} header runs past the end of the archive')
            pnm = hdr[:32].split(b'\0', 1)[0].decode('utf-8', 'replace')
            ecnt = struct.unpack_from('<I', hdr, 32)[0]
            if ecnt > (size - f.tell()) // 96: red(f'{label}: PKA package {pnm} lists {ecnt} entries, more than fit in the archive')
            raw = f.read(ecnt * 96)
            if len(raw) != ecnt * 96: red(f'{label}: PKA package {pnm} entries run past the end of the archive')
            for o in range(0, len(raw), 96):
                enm = raw[o:o + 64].split(b'\0', 1)[0].decode('utf-8', 'replace')
                if enm.lower().endswith(FALCOM_SKIP_EXT): continue
                names.setdefault(raw[o + 64:o + 96], (pnm, enm))
        cnt_raw = f.read(4)
        if len(cnt_raw) != 4: red(f'{label}: PKA file table count runs past the end of the archive')
        file_count = struct.unpack('<I', cnt_raw)[0]
        if file_count > (size - f.tell()) // 52: red(f'{label}: PKA file table lists {file_count} files, more than fit in the archive')
        ft_raw = f.read(file_count * 52)
        if len(ft_raw) != file_count * 52: red(f'{label}: PKA file table runs past the end of the archive')
        ft_end = f.tell()
        entries = []
        for o in range(0, len(ft_raw), 52):
            off, csz, usz, fl = struct.unpack_from('<QIII', ft_raw, o + 32)
            if csz and (off < ft_end or off > size or csz > size - off):
                red(f'{label}: PKA file entry {o // 52} ({csz:#x} bytes at {off:#x}) lies outside archive data ({ft_end:#x}..{size:#x})')
            if not csz: continue
            who = names.get(ft_raw[o:o + 32])
            if who is not None: entries.append((who[0], who[1], off, csz, usz, fl))
    return entries

def falcom_pka_jobs(files, parts=64):
    """Shard deduplicated Falcom .pka entries across pool workers by compressed size, without loading multi-GB archives into memory."""
    found, consumed, errors = [], set(), []
    for p, r in files:
        consumed.add(p)
        try: entries = falcom_pka_index(p, '/' + r)
        except (SystemExit, ValueError, OSError, struct.error) as e:
            errors.append((p, r, (FALCOM_PKA, None, unreadable_why(e, r)))); continue
        found.append((p, r, entries))
    jobs, step = errors, max(sum(e[3] for _, _, es in found for e in es) // parts, 1)
    for p, r, entries in found:
        cur, size = [], 0
        for e in entries:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, (FALCOM_PKA, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (FALCOM_PKA, tuple(cur))))
    return jobs, consumed

def falcom_pka_shaders(path, rel, entries, out):
    """Read and scan one shard of deduplicated Falcom .pka entries."""
    other = collections.Counter()
    with open(path, 'rb') as f:
        for pnm, enm, off, csz, usz, fl in entries:
            entry_label = f'/{rel}/{pnm}/{enm}'
            f.seek(off); raw = f.read(csz)
            if len(raw) != csz: red(f'{entry_label}: short read ({len(raw):#x} of {csz:#x} bytes)')
            m = falcom_decompress(raw, usz, fl, entry_label)
            if m is None: other[fl] += 1; continue
            before = len(out)
            scan_blob(m, entry_label, out)
            if len(out) == before and m[:4] == GLSLC_MAGIC: out.extend(glslc_shaders(m, entry_label, need=False))
    if other:
        print(f'[WARN] /{rel}: {sum(other.values())} entries not read, their storage flags (' +
              ', '.join(f'{f:#x} × {n}' for f, n in sorted(other.items())) +
              ') are not ones this reader knows (0 = stored, 1 = LZ4, 0x10 = zstd)', flush=True)

SHIFT_PKH = b'PKH\0'   # Shift / Marvelous big-endian pack index ('.pkh' paired with '.pk'; GOD EATER 3)
SHIFT_PKH_SKIP = (b'BNTX', b'@UTF', b'AFS2', b'@EFF', b'<?xm', b'\xff\xfeT\x00', b'80AE', b'BLP\0', b'TTBI')

def shift_pkh_index(pkh_path, pk_path, label):
    """Shift / Marvelous '.pkh' + '.pk' archive (GOD EATER 3: archive00.pk / archive_patch10.pk hold 503 KPKy .csp shader containers with 3,018 BNSH blocks).
    Layout of .pkh: big-endian magic 'PKH\\0', u32 entry_count, then entry_count × 24-byte {u32 hash, u32 flags, u64 offset, u32 usize, u32 csize}.
    csize > 0 entries are zlib-compressed; csize == 0 entries are stored verbatim of length usize."""
    with open(pkh_path, 'rb') as f:
        pkh = f.read()
    if len(pkh) < 8: red(f'{label}: PKH index is shorter than its header ({len(pkh)} bytes)')
    magic, count = struct.unpack_from('>4sI', pkh, 0)
    if magic != SHIFT_PKH: red(f'{label}: PKH header magic {magic.hex()}, expected {SHIFT_PKH.hex()}')
    need = 8 + count * 24
    if len(pkh) != need: red(f'{label}: PKH index is {len(pkh)} bytes, expected {need} for {count} entries')
    pk_size = os.path.getsize(pk_path)
    entries = []
    for i in range(count):
        h, flg, off, usize, csize = struct.unpack_from('>IIQII', pkh, 8 + i * 24)
        if flg: red(f'{label}: PKH entry {i} has unexpected flags {flg:#x}')
        stored = csize if csize else usize
        if stored and (off > pk_size or stored > pk_size - off):
            red(f'{label}: PKH entry {i} ({stored:#x} bytes at {off:#x}) lies outside .pk ({pk_size:#x} bytes)')
        if usize: entries.append((i, h, off, usize, csize))
    return entries

def shift_pkh_jobs(files, heads, parts=64):
    """Shard Shift / Marvelous .pkh / .pk entries across pool workers without linearly scanning multi-GB compressed .pk blobs."""
    by_path = dict(files)
    found, consumed, errors = [], set(), []
    for p, r in files:
        if heads.get(p, b'')[:4] != SHIFT_PKH or not p.lower().endswith('.pkh'): continue
        pk_path = p[:-1]
        if pk_path not in by_path: continue
        pk_rel = by_path[pk_path]
        consumed.add(p); consumed.add(pk_path)
        pfs_path = p[:-4] + ('.PFS' if p[-4:] == '.PKH' else '.pfs')
        if pfs_path in by_path: consumed.add(pfs_path)
        try: entries = shift_pkh_index(p, pk_path, '/' + r)
        except (SystemExit, ValueError, OSError, struct.error) as e:
            errors.append((pk_path, pk_rel, (SHIFT_PKH, None, unreadable_why(e, r)))); continue
        found.append((pk_path, pk_rel, entries))
    total = sum(len(es) for _, _, es in found)
    jobs, step = errors, max(total // parts, 1)
    for pk_path, pk_rel, entries in found:
        for i in range(0, len(entries), step):
            jobs.append((pk_path, pk_rel, (SHIFT_PKH, tuple(entries[i:i + step]))))
    return jobs, consumed

def shift_pkh_shaders(path, rel, entries, out):
    """Read and scan one shard of Shift / Marvelous .pk entries, peeking compressed headers to skip textures, audio and text."""
    with open(path, 'rb') as f:
        for idx, h, off, usize, csize in entries:
            entry_label = f'/{rel}#{idx}:{h:08x}'
            f.seek(off)
            if csize:
                head_raw = f.read(min(csize, 512))
                try: head = zlib.decompressobj().decompress(head_raw, 16)
                except zlib.error: head = b''
                if head[:4] in SHIFT_PKH_SKIP: continue
                if len(head_raw) < csize:
                    f.seek(off); raw = f.read(csize)
                else:
                    raw = head_raw
                if len(raw) != csize: red(f'{entry_label}: short read ({len(raw):#x} of {csize:#x} bytes)')
                try: m = zlib.decompress(raw)
                except zlib.error as e: red(f'{entry_label}: zlib error: {e}')
                if len(m) != usize: red(f'{entry_label}: inflated to {len(m):#x} bytes, expected {usize:#x}')
            else:
                head = f.read(min(usize, 16))
                if head[:4] in SHIFT_PKH_SKIP: continue
                if len(head) < usize:
                    f.seek(off); m = f.read(usize)
                else:
                    m = head
                if len(m) != usize: red(f'{entry_label}: short read ({len(m):#x} of {usize:#x} bytes)')
            scan_blob(m, entry_label, out)

TFXO = b'.tfxo file\0'
def tfxo_shaders(d, label):
    """YEBIS (Silicon Studio's post-effect library: bloom, glare, depth of field, SSAO …) keeps its compiled effects in one '.tfxo file' (Pokémon Sword 1.3.2: a 39.5 MB zlib stream in main,
    3,155 shaders, see tfxo_streams): a text header (the file length, the shader count, 'hlsl', 'TexUtil_NVN_NX', the technique list 'tech_…,vs_…,ps_…'), then the shaders, each a control section
    (its own length at +0x20: 0x850 on SDK 7) directly followed by its code area (control +0x704 bytes). The effect sets each stage as a program of its own (separable_pairs)"""
    return contiguous_shaders(d, label, 'TFXO')

def contiguous_shaders(d, label, tag):
    """NVN control sections immediately followed by their code areas."""
    out = []
    for m in re.finditer(re.escape(CTL_MAGIC), d):
        a = m.start()
        if a + 0x24 > len(d): continue   # the magic too near the end to start a control section
        n = struct.unpack_from('<I', d, a + 0x20)[0]
        if not 0x760 <= n <= 0x880: continue
        ctl = span(d, a, n, f'{label}: the control section at {a:#x}'); ncode = struct.unpack_from('<I', ctl, 0x704)[0]; code = d[a + n:a + n + ncode]
        st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code) if code[:4] == GFX_MAGIC else None
        if not st: red(f'{label}: the control section at {a:#x} is not followed by a code area')
        why = check(label, st, ctl, code)
        if why: red(f'{label}: shader at {a:#x}: {why}')
        out.append((f'{label}#{tag}@{a:#x}', st, ctl, code))
    return out

def tfxo_streams(d, label):
    """YEBIS effect files linked into a module as zlib streams (Pokémon Sword: one, at main+0x1c98ed9 in 1.3.2, read through the engine's own inflate): a stream is taken when its first bytes
    inflate to the '.tfxo file' header"""
    import zlib
    out = []
    for m in ZLIB_HEAD.finditer(d):
        try: head = zlib.decompressobj().decompress(d[m.start():m.start() + 4096], len(TFXO))   # a dynamic block's code tables come first
        except zlib.error: continue
        if head != TFXO: continue
        z = zlib.decompressobj(); x = z.decompress(d[m.start():])
        out += tfxo_shaders(x, f'{label}@{m.start():#x}')
    return out

RFRM, SNVN, NVN2 = b'RFRM', b'SNVN', b'NVN2'
SNVN_STREAM = re.compile(b'x|' + re.escape(bytes.fromhex('28b52ffd')))   # where a program record's stream may start: a zlib header, or a zstd frame (snvn_records)
def rfrm_order(d, o):   # the byte order of the RFRM form or chunk at o, from its u64 length at +4: big-endian in Tropical Freeze (the Wii U engine), little-endian in Metroid Prime
    # Remastered; the reading that is a length is the small one (the other has the length's low bytes at the top)
    return '<' if struct.unpack_from('<Q', d, o + 4)[0] < struct.unpack_from('>Q', d, o + 4)[0] else '>'

def rfrm_chunk(d, o):   # a Retro Studios RFRM chunk at o: fourcc, u64 data length, u32 version, u32 version; its data follows at +0x18. → (fourcc, data start, data end, byte order)
    e = rfrm_order(d, o)
    return d[o:o + 4], o + 0x18, o + 0x18 + struct.unpack_from(e + 'Q', d, o + 4)[0], e

def rfrm_chunks(d, a, b, e=None):
    """Walk Retro Studios RFRM chunks structurally over d[a:b], recursing into RFRM forms (0x20-byte header) and yielding leaf chunks (0x18-byte header).
    Structural walking avoids matching a fourcc that occurs by chance inside compressed shader data."""
    cur = a
    while cur + 0x18 <= b:
        tag = d[cur:cur + 4]
        eo = rfrm_order(d, cur) if e is None else e
        sz = struct.unpack_from(eo + 'Q', d, cur + 4)[0]
        if tag == RFRM:
            cend = cur + 0x20 + sz
            if cend > b: cend = min(b, cur + 0x18 + sz)
            if cur + 0x20 <= cend: yield from rfrm_chunks(d, cur + 0x20, cend, eo)
        else:
            cend = cur + 0x18 + sz
            if cend > b or cend <= cur: break
            yield tag, cur + 0x18, cend, eo
        cur = cend

def snvn_records(d, a, b, label, e='>', *, nvn2=False):
    """The program records of an SNVN or NVN2 chunk's data d[a:b]: each a u32 code length, u32 control length, a byte (0), u32 stream length (in the chunk's byte order e), then a zlib or zstd stream that inflates to
    exactly the two lengths: every stage's code area back to back, then their control sections in the same order (0x840 bytes each on SDK 4, 0x880 on SDK 12; control +0x704 = its code length;
    NVN2 chunks use NVN2 control sections with own length at +0x30 and code length at +0x44).
    The tables before the records differ between files (MaterialArchive.arc's SNVN/NVN2 has one of 1,374/1,740 (offset, length) pairs, a material's has none), so the records are found by their
    own lengths: a stream header whose preceding 13 bytes give a stream that ends at exactly that length and inflates to exactly code + control bytes. Metroid Prime 4: Beyond (SDK 19)
    has the same 13 bytes before a zstd stream instead (the program's frame, then an empty one, both inside the stream length), and control sections of 0x880 bytes still, most with the
    12-byte entries of +0x7e8 after them (nctl 0x1118 for two stages, one with two entries; so nctl is only a multiple of 4); 44 bytes the lengths do not count follow each stream. → [(offset, [(ctl, code), …])]"""
    import zlib
    kind = 'NVN2' if nvn2 else 'SNVN'
    out, i = [], a + 12
    while m := SNVN_STREAM.search(d, i + 1, b):
        i = m.start()
        ncode, nctl, _, nz = struct.unpack_from(e + 'IIBI', d, i - 13)
        if not (nctl and not nctl % 4 and nctl < 1 << 20 and ncode < 1 << 24 and 0 < nz <= b - i): continue
        if d[i] == 0x78:
            z = zlib.decompressobj()
            try: y = z.decompress(d[i:i + nz])
            except zlib.error: continue
            if not z.eof or z.unused_data: continue
        else:
            try: y = zstd_mod().decompress(d[i:i + nz])
            except Exception: continue   # not a stream of whole frames: the magic's four bytes inside other data
        if len(y) != ncode + nctl: continue
        stages, k, c = [], 0, ncode
        while c < len(y):
            if y[c:c + 4] != CTL_MAGIC: red(f'{label} {kind} record @{i:#x}: no control section at {c:#x}')
            if nvn2:
                if c + NVN2_KEY_CTL > len(y) or not nvn2_ctl(y[c:c + NVN2_KEY_CTL]): red(f'{label} NVN2 record @{i:#x}: bad NVN2 control section at {c:#x}')
                n, nk = struct.unpack_from('<I', y, c + 0x30)[0], struct.unpack_from('<I', y, c + 0x44)[0]
                if n < NVN2_KEY_CTL or c + n > len(y) or k + nk > ncode: red(f'{label} NVN2 record @{i:#x}: bad NVN2 stage lengths at {c:#x}')
            else:
                n, nk = struct.unpack_from('<I', y, c + 0x20)[0], struct.unpack_from('<I', y, c + 0x704)[0]
                x, xn = struct.unpack_from('<II', y, c + 0x7e8)   # data GLSLC put after the section, not in its own length: 4 vertex stages of Metroid Prime Remastered's
                if xn and x >= n: n = x + xn                       # MaterialArchive.arc have 16 12-byte entries at +0x880 (+0x7e8 0x880, +0x7ec 0xc0, +0x7f0 16)
            stages.append((y[c:c + n], y[k:k + nk])); k += nk; c += n
            if c < len(y) and y[c:c + 4] != CTL_MAGIC: c = ncode + (c - ncode + 15 & ~15)   # Metroid Prime 4: the next section starts on 16 bytes (one entry after a first stage: 0x890)
        if k != ncode: red(f'{label} {kind} record @{i:#x}: the code areas end at {k:#x}, the control sections start at {ncode:#x}')
        out.append((i, stages)); i += nz - 1
    return out

def snvn_shaders(d, label, *, nvn2=None):
    """Retro Studios' engine (Donkey Kong Country: Tropical Freeze, Metroid Prime Remastered, Metroid Prime 4: Beyond): NVN programs in SNVN chunks (Switch 1) or NVN2 chunks (Switch 2),
    beside the D3D bytecode (DXBC) of the same materials in an SDX chunk. MaterialArchive.arc is one RFRM 'MTRL' form holding them; the .pak archives hold more in their MTRL resources
    (rfrm_shaders). Each record is one program, so its stages pair with each other (var_pairs)"""
    use_nvn2 = bool(TARGET_NVN2) if nvn2 is None else nvn2
    want = NVN2 if use_nvn2 else SNVN
    kind = 'NVN2' if use_nvn2 else 'SNVN'
    out = []
    for tag, a, b, e in rfrm_chunks(d, 0, len(d)):
        if tag != want: continue
        for i, stages in snvn_records(d, a, b, label, e, nvn2=use_nvn2):
            for ctl, code in stages:
                st = nvn2_stage(ctl, code) if use_nvn2 else glslc_stage(ctl, code)
                why = check(label, st, ctl, code) if st else 'no stage in the code area'
                if why: red(f'{label} {kind} record @{i:#x}: {why}')
                out.append((f'{label}#{kind}@{i:#x}#var', st, ctl, code))
    return out

def retro_lzss8(s, n):
    """Retro's LZSS on 8-bit units (CLZSSDecompressor::DecompressBuffer8, Tropical Freeze main+0xb4714): a flag byte read from its high bit; a set bit is a back reference
    of two bytes (length = high nibble + 3, distance = the other 12 bits), a clear one a literal byte. → the first n bytes, or None when the stream runs out or points before its start"""
    out, i, flags, left = bytearray(), 0, 0, 0
    try:
        while len(out) < n:
            if not left: flags, i, left = s[i], i + 1, 8
            if flags & 0x80:
                ln, dist = (s[i] >> 4) + 3, (s[i] & 0xf) << 8 | s[i + 1]; i += 2
                if not 0 < dist <= len(out): return None
                for _ in range(ln): out.append(out[-dist])
            else:
                out.append(s[i]); i += 1
            flags, left = flags << 1 & 0xff, left - 1
    except IndexError: return None
    return bytes(out[:n])

def retro_main_forms(d, label):
    """RFRM forms compressed into main with CBufferedCompression: a type byte and three zero bytes, then the data. Tropical Freeze's startup material archive
    (NMaterialStartup::get_startup_archive_compressed_buffer, main+0x1510cf8, 5,870 bytes; ImportStartupArchive inflates it at boot) is type 1, LZSS on 8-bit units (retro_lzss8),
    an RFRM 'MTRL' form like MaterialArchive.arc: four programs, among them the CGraphicsUtilCache quads that draw the title logo. Its SNVN copies of shared code areas carry
    other control sections (+0x7d0 differs) than MaterialArchive.arc's, so they are keys of their own. Found by the stream's first literals 'RFRM'; the form's own length (+4) gives the size"""
    out = []
    for m in re.finditer(b'RFRM', d):
        p = m.start()
        if p < 5 or d[p - 5] != 1 or d[p - 4:p - 1] != b'\0\0\0': continue
        head = retro_lzss8(d[p - 1:], 0x20)
        if not head or head[:4] != RFRM or head[0x14:0x18] != b'MTRL': continue
        x = retro_lzss8(d[p - 1:], 0x20 + struct.unpack_from(rfrm_order(head, 0) + 'Q', head, 4)[0])
        if x: out += snvn_shaders(x, f'{label}@{p - 5:#x}')
    return out

def rfrm_shaders(d, label):
    """A Retro Studios RFRM file: a 'PACK' archive (the .pak files) or a single form (MaterialArchive.arc, an 'MTRL' form). A pack's 'ADIR' chunk lists its resources: u32 count, then
    the entries, in the chunk's byte order. Tropical Freeze's (big-endian, the chunk right in the pack) are 36 bytes {fourcc type, 16-byte GUID, u64 offset, u64 length}; Metroid Prime
    Remastered's (little-endian, the chunk in a 'TOCC' form, the pack's first) are 52 bytes {fourcc type, 16-byte GUID, u32 version, u32 version, u64 offset, u64 length, u64 stored length},
    the stored length shorter for a compressed resource (none of its 778 MTRL resources is). Only 'MTRL' resources hold shaders (795 in Tropical Freeze's packs): an RFRM form whose data
    after its 0x20-byte header is a zlib stream, holding an RFRM 'MTRL' form with an SNVN chunk (in Metroid Prime Remastered after an 'EXPT' chunk). Metroid Prime 4: Beyond's entries
    are 60 bytes, the 52 and a u64 0, and the data of its MTRL forms is a zstd stream; its other resource types may be stored compressed (CBufferedCompression, as in retro_main_forms)"""
    if d[0x14:0x18] != b'PACK': return snvn_shaders(d, label)
    out, a = [], d.find(b'ADIR', 0x20)
    if a < 0: red(f'{label}: RFRM PACK without an ADIR chunk')
    _, _, end, o = rfrm_chunk(d, a)
    n = struct.unpack_from(o + 'I', d, a + 0x18)[0]
    size = (end - a - 0x1c) // n if n else 36
    if size not in (36, 52, 60) or a + 0x1c + n * size != end: red(f'{label}: ADIR of {n} entries in {end - a - 0x1c:#x} bytes, neither 36, 52 nor 60 bytes each')
    for i in range(n):
        e = a + 0x1c + size * i
        if d[e:e + 4] != b'MTRL': continue
        off, ln = struct.unpack_from(o + 'QQ', d, e + (20 if size == 36 else 28))
        stored = ln if size == 36 else struct.unpack_from(o + 'Q', d, e + 44)[0]
        if stored != ln: red(f'{label}: MTRL resource {d[e + 4:e + 20].hex()} is stored compressed ({stored:#x} of {ln:#x} bytes), which this reader does not decode')
        r = d[off:off + ln]
        if r[:4] != RFRM: red(f'{label}: MTRL resource {d[e + 4:e + 20].hex()} is not an RFRM form')
        if r[0x20:0x21] == b'\x78': r = zlib.decompress(r[0x20:])
        elif r[0x20:0x24] == ZSTD_MAGIC: r = zstd_mod().decompress(r[0x20:])
        out += snvn_shaders(r, f'{label}/{d[e + 4:e + 20].hex()}')
    return out

GFPAK = b'GFLXPACK'

def gfpak_members(d, label):
    """Game Freak's GFPAK archive (Pokémon Sword: 7,699 '.gfpak' files under bin/archive, 7.9 GB): 'GFLXPACK', u32 version 0x1000, u32 0, u32 file count, u32 folder count,
    u64 offset of the file table, u64 offset of the file hashes (FNV-1a 64 of each path; no names are stored), u64 offset of the folder table pointers. The file table holds
    0x18 bytes per file {u16 level, u16 compression, u32 length, u32 stored length, u32 0, u64 data offset}: compression 0 stored, 1 zlib, 2 LZ4 (one block), 3 Oodle Kraken (pkNX).
    Every entry of Sword's is LZ4; Pokémon Legends: Arceus's are Oodle Kraken, decoded with the game's own decoder as Trinity's packs are (oodle; profile_guess.py build_sources
    has the NSP script set DM_OODLE_HOST for them). Inside: BNTX textures, BNSH shader archives (the models' and effects'), the models and animations. → (#index, data) of each entry"""
    if d[8:12] != b'\0\x10\0\0': red(f'{label}: GFPAK version {d[8:12].hex()}, not 0x1000')
    n, _, files = struct.unpack_from('<IIQ', d, 0x10)
    for i in range(n):
        ct, usz, csz, off = struct.unpack_from('<2xHII4xQ', d, files + 0x18 * i)
        raw = d[off:off + csz]
        if ct == 2: data = lz4_block(raw, usz, where=f'{label}#{i}')
        elif ct == 1: data = __import__('zlib').decompress(raw)
        elif ct == 0: data = raw
        elif ct == 3: data = oodle(raw, usz)
        else: red(f'{label}: entry {i} has compression {ct}, which this reader does not decode')
        if len(data) != usz: red(f'{label}#{i}: {len(data):#x} bytes, the entry says {usz:#x}')
        yield f'#{i}', data

NLG_DICT = bytes.fromhex('5824f3a9')
def nlg_dict(d, label):
    """Next Level Games' archive index (Luigi's Mansion 3: '<name>.dict' beside '<name>.data', every RomFS file but the Wwise banks): u32 magic 0xa9f32458, u8 4, u8 1, u8 compressed,
    u8 0, u32 the largest stored chunk, u8 chunk count, u8 record count, u8 name count, u8 0; then one 0x18-byte record per variant {u32 hash, u16 top-level entry count of its
    table, u16, u8 chunk of each of its 16 sections (0 = none)}, one 0x10-byte chunk per piece of data {u32 offset, u32 length, u32 stored length (one zlib stream), u16 alignment
    (log2 in the low 5 bits), u8 file, u8 GPU memory}, and the file names ('.data', '.debug', '.nxpc'). Record v's own entry table is chunk v: 12 bytes per entry {u32 kind (bit 31: a
    list of w1 entries from entry w2; bits 27..30 section; bits 22..26 log2 alignment), u32 length, u32 offset in the section}. The game reads the archive in main+0x1ba00 (Luigi's
    Mansion 3 1.4.0). → (compressed, records [(top, chunks)], chunks [(offset, length, stored, file)], file names)"""
    nchunk, nrec = (d[0xc], d[0xd]) if len(d) >= 0x10 else (0, 0)
    co = 0x10 + 0x18 * nrec
    # The layout above, checked before it is read: Mario Strikers: Battle League's (another revision, PR #282) stopped the split with an IndexError that named no file
    if len(d) < co + 0x10 * nchunk or nrec > nchunk or any(c >= nchunk for i in range(nrec) for c in d[0x18 + 0x18 * i:0x28 + 0x18 * i]):
        red(f'{label}: the index ({len(d):#x} bytes, header {d[4:0x10].hex(" ")}) is not in the layout of Luigi\'s Mansion 3\'s archives, the only one nlg_dict reads')
    comp, nname = d[6], d[0xe]
    recs = [(struct.unpack_from('<H', d, 0x14 + 0x18 * i)[0], list(d[0x18 + 0x18 * i:0x28 + 0x18 * i])) for i in range(nrec)]
    chunks = [struct.unpack_from('<3I2xB', d, co + 0x10 * i) for i in range(nchunk)]
    names = d[co + 0x10 * nchunk:].split(b'\0')[:nname]
    return comp, recs, chunks, [n.decode('latin-1') for n in names]

def nlg_walk(tab, start, count, out):
    """The plain entries of a variant's table in the game's order (lists inline, depth first; main+0x1cbd0)"""
    for i in range(start, start + count):
        w0, w1, w2 = struct.unpack_from('<3I', tab, 12 * i)
        if w0 >> 31: nlg_walk(tab, w2, w1, out)
        else: out.append(i)

def nlg_patch_section(tab, order, s, old, body, cut, end, size):
    """An update's section s, rebuilt as the game does after loading the old one (main+0x1c8d0 and main+0x1cbd0, Luigi's Mansion 3 1.4.0): the entries of section s in table order are packed
    from the start of the section at their alignment, each taking its data from the old section (offsets below its length) or from the update's body (the rest, counted from the old length),
    and the entry's offset becomes the new one. The game does it in place and keeps a copy of old[cut:end] for the data the packing overwrites before it is read; this does the same"""
    buf = bytearray(max(len(old), size)); buf[:len(old)] = old
    keep, cur = bytes(old[cut:end]) if end else b'', 0
    for i in order:
        w0, n, src = struct.unpack_from('<3I', tab, 12 * i)
        if (w0 >> 27) & 0xf != s: continue
        al = 1 << ((w0 >> 22) & 0x1f) if w0 & 0x7c00000 else 1
        cur = (cur + al - 1) & -al
        if src >= len(old): buf[cur:cur + n] = body[src - len(old):src - len(old) + n]
        elif end and cut <= src < end: buf[cur:cur + n] = keep[src - cut:src - cut + n]
        elif src != cur: buf[cur:cur + n] = bytes(buf[src:src + n])
        struct.pack_into('<I', tab, 12 * i + 8, cur); cur += n
    return bytes(buf[:size])

def nlg1_shaders(d, stem, label, out):
    """Revision 1 (Luigi's Mansion 2 HD). Each bundle/variant names its entry table
    by chunk. Material records give offsets relative to the program chunk, identified
    by its HSOG header at the first record. Skip the unshipped debug file."""
    bundles, variants, files = field(d, '<HBB', 16, label)
    tables = 20 + 12 * variants
    start = tables + 4 * bundles * variants
    count = field(d, '<I', 8, label)[0]
    end = start + 16 * count
    if end > len(d): red(f'{label}: truncated NLG chunk table')
    if not files or not d.startswith(b'.data\0', end) or not os.path.exists(stem + '.data'): return
    chunks = list(struct.iter_unpack('<3I2xBx', d[start:end]))
    with open(stem + '.data', 'rb') as f:
        for i, (top, ci) in enumerate(struct.iter_unpack('<HH', d[tables:start])):
            if ci >= count: red(f'{label}: invalid NLG table chunk {ci}')
            pos, length, stored, file = chunks[ci]
            if file or stored: continue
            if top * 12 > length: red(f'{label}: truncated NLG entry table')
            f.seek(pos)
            table = f.read(top * 12)
            if len(table) != top * 12: red(f'{label}: short NLG table read')
            programs = [(size, off) for kind, size, off in struct.iter_unpack('<III', table) if kind & 0x803fffff == 0x1b400]
            if not programs: continue
            extent = max(off + size for size, off in programs)
            for base, limit, stored, file in chunks:
                if file or stored or limit < extent: continue
                f.seek(base + programs[0][1])
                if f.read(4) != b'HSOG': continue
                for size, off in programs:
                    f.seek(base + off)
                    nlg_hsog(f.read(size), f'{label}#HSOG{i}@{off:#x}', out)
                break
            else: red(f'{label}: missing HSOG program chunk')


def nlg_hsog(data, label, out):
    """One HSOG program: a 128-byte header, all code areas, then their controls in matching order."""
    if len(data) < 128 or data[:4] != b'HSOG': red(f'{label}: missing HSOG header')
    codes, controls = struct.unpack_from('<II', data, 8)
    p, c = 128, 128 + codes
    if not controls or c + controls != len(data): red(f'{label}: invalid HSOG lengths')
    while c < len(data):
        if c + 0x708 > len(data) or data[c:c + 4] != CTL_MAGIC: red(f'{label}: invalid HSOG control at {c:#x}')
        n = struct.unpack_from('<I', data, c + 0x20)[0]
        size = struct.unpack_from('<I', data, c + 0x704)[0]
        if n < 0x708 or c + n > len(data) or not size or p + size > 128 + codes: red(f'{label}: invalid HSOG stage lengths')
        ctl, code = data[c:c + n], data[p:p + size]
        st = glslc_stage(ctl, code)
        if not st or check(label, st, ctl, code): red(f'{label}: invalid HSOG stage at {c:#x}')
        out.append((f'{label}#var', st, ctl, code))
        p += size
        c += n
    if p != 128 + codes: red(f'{label}: unused HSOG code')


def nlg_shaders(path, label, out):
    """Shaders of a Next Level Games archive (nlg_dict). Luigi's Mansion 3 keeps all 5,149 of the base game (5,317 in update 1.4.0) in init: section 8 of each variant starts with the control
    sections back to back (0x850 bytes each), section 7 with their code areas in the same order (a compute code area without a header), and the engine makes one program per stage. An update
    ships '<name>.patch' beside the unchanged archive: u64 the variants it patches (bit = record), u32 offset, stored and inflated length of its body (one zlib stream: 16 u32 section
    offsets, 16 u16 alignments, then each section's new data), then per patched variant (in record order) 0xd0 bytes {u32 offset, stored length and entry count of its new table (one zlib
    stream), u16 top-level entry count, u16, u32 new length of each of 16 sections, 16 u32 end and 16 u32 start of the old data the packing overwrites before reading it} (main+0x1bb60).
    Every variant whose files are in RomFS is read (the 13 even records; the odd ones point into '.nxpc', which is not shipped), and the shaders found pair by order (checked one by one)"""
    import zlib
    with open(path, 'rb') as f: d = f.read()
    stem = path[:-len('.dict')]
    if d[4:6] == b'\x01\x01': return nlg1_shaders(d, stem, label, out)
    if d[4:6] == NLG4_DICT: return nlg4_shaders(d, stem, label, out)
    comp, recs, chunks, names = nlg_dict(d, label)
    files = {i: open(stem + nm, 'rb').read() for i, nm in enumerate(names) if os.path.exists(stem + nm)}
    patch = open(stem + '.patch', 'rb').read() if os.path.exists(stem + '.patch') else None
    cache = {}
    def chunk(ci):
        if ci not in cache:
            off, n, stored, f = chunks[ci]
            raw = files[f][off:off + (stored if comp else n)]   # an archive stored as is keeps 0 there (Movies, flow)
            cache[ci] = zlib.decompressobj().decompress(raw) if comp else raw[:n]
            if len(cache[ci]) != n: red(f'{label}: chunk {ci} inflates to {len(cache[ci]):#x} bytes, the index says {n:#x}')
        return cache[ci]
    mask, body = 0, b''
    if patch:
        mask, (boff, bstored, bn) = struct.unpack_from('<Q', patch)[0], struct.unpack_from('<3I', patch, 8)
        body = zlib.decompress(patch[boff:boff + bstored])
        if len(body) != bn: red(f'{label}: the patch body inflates to {len(body):#x} bytes, its header says {bn:#x}')
        bsec = struct.unpack_from('<16I', body)
    for v, (top, secs) in enumerate(recs):
        if any(chunks[ci][3] not in files for ci in [v] + [c for c in secs if c]): continue   # a variant of a file the game does not ship
        if mask >> v & 1:
            r = struct.unpack_from('<4I48I', patch, 0x18 + 0xd0 * bin(mask & ((1 << v) - 1)).count('1'))
            tab = bytearray(zlib.decompress(patch[r[0]:r[0] + r[1]]))
            if len(tab) != 12 * r[2]: red(f'{label}: variant {v} patch table has {len(tab)} bytes for {r[2]} entries')
            order = []; nlg_walk(tab, 0, r[3] & 0xffff, order)
            sec = {}
            def section(s):
                if s not in sec:
                    old = chunk(secs[s]) if secs[s] else b''
                    sec[s] = nlg_patch_section(tab, order, s, old, body[bsec[s]:bsec[s + 1] if s < 15 else len(body)], r[36 + s], r[20 + s], r[4 + s])
                return sec[s]
            live = [s for s in range(16) if r[4 + s]]
        else:
            section = lambda s: chunk(secs[s]); live = [s for s in range(16) if secs[s]]
        for c in [s for s in live if section(s)[:4] == CTL_MAGIC]:
            ctls = section(c); n = struct.unpack_from('<I', ctls, 0x20)[0]
            for k in live:   # the section whose data pairs with every control section in turn: code areas back to back from its start
                if k == c: continue
                code, found, p, i = section(k), [], 0, 0
                while ctls[i * n:i * n + 4] == CTL_MAGIC:
                    ctl = ctls[i * n:(i + 1) * n]; ln = struct.unpack_from('<I', ctl, 0x704)[0]; cd = code[p:p + ln]
                    st = glslc_stage(ctl, cd)
                    if not st or check(label, st, ctl, cd): found = None; break
                    found.append((f'{label}#NLG{v}:{c}@{i * n:#x}', st, ctl, cd)); p += ln; i += 1
                if found: out.extend(found); break
            else: red(f'{label}: variant {v} section {c} holds control sections, but no section of the variant holds their code areas in order')

NLG4_DICT, NLG4_PATCH = b'\x04\x04', b'\x04\x05'
NLG4_GROUP = [(1, 1), (2, 2), (1, 3), (2, 4)]   # (kind, number) of a shader's four entries
def zstd_frame_len(d, p):
    """Stored length of the zstd frame at p, from its header and block headers (RFC 8878: frame header descriptor {bits 0-1 dictionary ID size, bit 2 checksum, bit 5 single segment,
    bits 6-7 content size}; 3-byte block headers {bit 0 last, bits 1-2 type (1 = RLE: one stored byte), bits 3-23 size})"""
    fhd = d[p + 4]; single = fhd >> 5 & 1
    q = p + 5 + (1 - single) + (0, 1, 2, 4)[fhd & 3] + ((single, 2, 4, 8)[fhd >> 6])
    while True:
        h = int.from_bytes(d[q:q + 3], 'little'); q += 3 + (1 if h >> 1 & 3 == 1 else h >> 3)
        if h & 1: return q + 4 * (fhd >> 2 & 1) - p

def nlg4_unzs(d):
    """zstd frames, decompressed as one stream (the zstd command is fed bytes so this also works inside a RomFS image). A '.data' pads some
    frames to 8 bytes (init.data: the third at 0x26688 after one ending at 0x26683) and the command stops at the padding, so each frame is measured and the zero gaps are left out"""
    frames, p = [], 0
    while p < len(d):
        if d[p:p + 4] == ZSTD_MAGIC: n = zstd_frame_len(d, p); frames.append(d[p:p + n]); p += n
        elif not d[p]: p += 1
        else: red(f'not a zstd frame at {p:#x} ({d[p:p + 8].hex(" ")})')
    return subprocess.run(['zstd', '-d', '-c', '-q'], input=b''.join(frames), capture_output=True, check=True).stdout

def nlg4_programs(idx):
    """The shader table of a revision-4 index: 12-byte entries {u8 kind (1 code area, 2 control section), u16 type, u8 number, u32 length, u32 offset in its section}, four per shader
    numbered 1 to 4 (1 its code area, 2 its control section; 3 and 4 the same kinds in the '.debug' / '.nxpc' files, which are not shipped: offset 0xffffffff in a patch), all of one type
    (0x0db4 in Mario Strikers: Battle League), found by its first group.
    → [(code length, code offset, control length, control offset)]"""
    for p in range(0, len(idx) - 48, 4):
        e = [struct.unpack_from('<3I', idx, p + 12 * k) for k in range(4)]
        if [(w0 & 0xff, w0 >> 24) for w0, _, _ in e] == NLG4_GROUP and len({w0 >> 8 & 0xffff for w0, _, _ in e}) == 1 and 0x760 <= e[1][1] <= 0x880: break
    else: return []
    kind, out = e[0][0] >> 8 & 0xffff, []
    while p + 48 <= len(idx):
        e = [struct.unpack_from('<3I', idx, p + 12 * k) for k in range(4)]
        if [(w0 & 0xff, w0 >> 24) for w0, _, _ in e] != NLG4_GROUP or any(w0 >> 8 & 0xffff != kind for w0, _, _ in e): break
        out.append((e[0][1], e[0][2], e[1][1], e[1][2])); p += 48
    return out

def nlg4_place(buf, offs, magics):
    """Where a section starts in buf: the first start s for which every offset lands on one of magics (a control section, or a code area's header). → s, or None"""
    first = min(offs)
    for q in sorted(q for m in magics for q in range(buf.find(m), len(buf), 4) if q >= 0 and buf[q:q + 4] == m):
        s = q - first
        if s >= 0 and all(buf[s + o:s + o + 4] in magics for o in offs): return s
    return None

def nlg4_shaders(d, stem, label, out):
    """Shaders of a revision-4 Next Level Games archive (Mario Strikers: Battle League; header u8 4, u8 4, u8 3 (zstd) after the magic, then 0x20 bytes, u32 stored length of the index and
    six more words; the index is one zstd frame at +0x40). Unlike Luigi's Mansion 3's, the '.data' beside it is one stream of zstd frames (2 MB each, back to back) whose concatenation is the
    archive's sections, and the index's shader table (nlg4_programs) gives each program's code area and control section as an offset in its section. Strikers keeps them all in init (2,648 in
    1.0.0: 879 indices read, no other holds the table): the control sections back to back (0x880 bytes each), the code areas back to back in the same order.
    An update ships '<name>.patch' (u8 4, u8 5, u8 3, u8 0, u32 inflated body length, u32 entry count of its new table, two more words, then the body: one zstd frame at +0x18) whose body
    starts with the new table and the new shader table (3,149 programs in 1.3.2, the same count the game passes to nvnProgramSetShaders at boot); an offset below the old section's length
    reads the old data, the rest the body's new data counted from that length (as Luigi's Mansion 3's patch_section).
    Not read from the index yet: where each section starts in the stream (and in the body). Each is the one start for which every offset of its kind lands on a control section / a code area
    that check() accepts, so a wrong start cannot pass; the layout of the rest of the index (sections, chunks, names) is not decoded. BNSH containers in any archive's data are read as everywhere else (scan_blob)"""
    progs = nlg4_programs(nlg4_unzs(d[0x40:]))
    data = nlg4_unzs(open(stem + '.data', 'rb').read())
    patch = open(stem + '.patch', 'rb').read() if os.path.exists(stem + '.patch') else None
    if patch and patch[4:6] != NLG4_PATCH: red(f'{label}: the patch header {patch[4:8].hex(" ")} is not a revision-4 patch')
    body = nlg4_unzs(patch[0x18:]) if patch else b''
    # NintendoWare Ui2d / Font keep BNSH containers in the data of other archives (Strikers' FrontEnd/Persistent: 19 of them, global, the tutorials): the menu text and the
    # tutorial overlays draw with them (41 shaders; without them the run reported eight programs not in the shader map and the quick-match menu showed no text). Unchanged
    # containers are in the base data, those an update replaced whole in the patch body
    for name, buf in (('', data), ('.patch', body)):
        if b'BNSH\0\0\0\0' in buf: scan_blob(buf, label + name, out)
    if not progs: return   # no shader table: models, textures, sounds
    def at(buf, s, o, n): return buf[s + o:s + o + n]
    CTL, CODE = (CTL_MAGIC,), (GFX_MAGIC, CS_MAGIC)
    old = progs
    cs0, ks0 = nlg4_place(data, [p[3] for p in old], CTL), nlg4_place(data, [p[1] for p in old], CODE)
    if cs0 is None or ks0 is None: red(f'{label}: no start of the control / code section fits all {len(old)} programs of the shader table')
    ctl_old, code_old = max(p[2] + p[3] for p in old), max(p[0] + p[1] for p in old)
    cs1, ks1 = None, None
    if patch:
        if len(body) != struct.unpack_from('<I', patch, 8)[0]: red(f'{label}: the patch body inflates to {len(body):#x} bytes, its header says {struct.unpack_from("<I", patch, 8)[0]:#x}')
        progs = nlg4_programs(body)
        if not progs: red(f'{label}: the patch body has no shader table')
        nc, nk = [p[3] - ctl_old for p in progs if p[3] >= ctl_old], [p[1] - code_old for p in progs if p[1] >= code_old]
        cs1, ks1 = nlg4_place(body, nc, CTL) if nc else 0, nlg4_place(body, nk, CODE) if nk else 0
        if cs1 is None or ks1 is None: red(f'{label}: no start of the patch body\'s new control / code data fits its programs')
    for i, (kn, ko, cn, co) in enumerate(progs):
        ctl = at(data, cs0, co, cn) if co < ctl_old else at(body, cs1, co - ctl_old, cn)
        code = at(data, ks0, ko, kn) if ko < code_old else at(body, ks1, ko - code_old, kn)
        st = glslc_stage(ctl, code); why = 'no stage' if not st else check(label, st, ctl, code)
        if why: red(f'{label}: program {i} of the shader table{" (patched)" if patch else ""}: {why}')
        out.append((f'{label}#NLG4{"p" if patch else ""}:{i}', st, ctl, code))

BHD5, DCX, BND3, BND4, CGSB = b'BHD5', b'DCX\0', b'BND3', b'BND4', b'CGSB'
def bhd5_entries(path):
    """FromSoftware's dvdbnd archive (Dark Souls Remastered: dvdbnd0.bdt and dvdbnd1.bdt, 3.6 GB, starting 'BDF3'), indexed by the .bhd5 file beside it: 'BHD5', 0xff (little-endian), u32 1, u32 file size,
    u32 bucket count, u32 0, u64 bucket table offset; each 16-byte bucket {u32 count, u32, u64 offset} points at count 16-byte entries {u32 path hash, u32 size, u64 offset in the .bdt}.
    The index holds only path hashes, no names. → [(hash, offset, size)], or None when there is no index beside the file"""
    idx = path[:-4] + '.bhd5'
    if not path.endswith('.bdt') or not os.path.exists(idx): return None
    with open(idx, 'rb') as f: d = f.read()
    if d[:5] != BHD5 + b'\xff': red(f'{idx}: not a little-endian BHD5 index')
    nb, tab = struct.unpack_from('<I4xQ', d, 0x10)
    out = []
    for i in range(nb):
        n, _, at = struct.unpack_from('<IIQ', d, tab + 16 * i)
        out += [(h, off, size) for h, size, off in struct.iter_unpack('<IIQ', d[at:at + 16 * n])]
    return out

def bdt_jobs(files, parts=64):
    """The entries of every dvdbnd archive, in ranges of about equal stored size, one scan job each. → ([(path, rel, entries), …], the .bdt paths taken)"""
    jobs, taken = [], set()
    for p, r in files:
        ents = bhd5_entries(p)
        if ents is None: continue
        taken.add(p); ents.sort(key=lambda e: e[1]); step, cur, size = sum(e[2] for e in ents) / parts, [], 0
        for e in ents:
            cur.append(e); size += e[2]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
    return jobs, taken

def undcx(d, label):
    """FromSoftware's DCX container (big-endian): 'DCX\\0', +0x18 'DCS\\0' u32 length, u32 stored length, +0x24 'DCP\\0' + the method, +0x44 'DCA\\0' u32 8, then the stream. Dark Souls Remastered
    uses DFLT (a zlib stream); ELDEN RING Tarnished Edition uses DFLT and KRAK (Oodle Kraken, decoded by the game's own OodleLZ_Decompress in DM_OODLE_SERVE)"""
    import zlib
    n, csz = struct.unpack_from('>II', d, 0x1c)
    method = d[0x28:0x2c]
    if d[0x44:0x48] != b'DCA\0' or method not in (b'DFLT', b'KRAK'): red(f'{label}: DCX method {method}: only DFLT and KRAK are known')
    body = d[0x4c:0x4c + csz]
    out = zlib.decompress(body) if method == b'DFLT' else oodle(body, n)
    if len(out) != n: red(f'{label}: DCX holds {len(out):#x} bytes, its header says {n:#x}')
    return out

def bnd4_members(d, label):
    """FromSoftware's BND4 archive (ELDEN RING Tarnished Edition): 'BND4', +0x0c u32 count, +0x10 u64 header size (0x40), +0x18 8-byte version, +0x20 u64 entry size (0x24), +0x28 u64 data offset,
    +0x30 u8 unicode names, +0x31 u8 format (0x54 / 0x74), then 0x24-byte entries {u32 flags, i32 -1, u64 stored size, u64 raw size, u32 offset, u32 ID, u32 name offset}. → (name, data)"""
    cnt, hdr_sz, _, ent_sz, _ = struct.unpack_from('<IQ8sQQ', d, 0x0c)
    uni, fmt = d[0x30], d[0x31]
    if fmt not in (0x54, 0x74) or ent_sz != 0x24: red(f'{label}: BND4 format {fmt:#x}, entry size {ent_sz:#x}: only formats 0x54 / 0x74 with 0x24-byte entries are known')
    if hdr_sz + cnt * ent_sz > len(d): red(f'{label}: BND4 entry table past end')
    for i in range(cnt):
        _, _, csz, usz, off, _, nm = struct.unpack_from('<IIQQIII', d, hdr_sz + ent_sz * i)
        if csz != usz: red(f'{label}: BND4 entry {i} is compressed ({csz:#x} of {usz:#x} bytes)')
        if off + csz > len(d): red(f'{label}: BND4 entry {i} past end ({off:#x}+{csz:#x} > {len(d):#x})')
        if uni:
            end = nm
            while end + 1 < len(d) and d[end:end + 2] != b'\0\0': end += 2
            name = d[nm:end].decode('utf-16-le', 'replace').replace('\\', '/')
        else:
            end = d.find(b'\0', nm)
            name = d[nm:len(d) if end < 0 else end].decode('shift-jis', 'replace').replace('\\', '/')
        yield name, d[off:off + csz]

def cgsb_shader(d, label):
    """FromSoftware's Switch 2 shader container (ELDEN RING Tarnished Edition): 'CGSB', u32 0x00112233, u16 version, u16 stage, u32 0, u64 offset to 'NVN ' block (+0x18);
    the 'NVN ' block holds {u32 'NVN ', u32 version, u64 0, u64 code_off, u64 code_sz, u64 ctl_off, u64 ctl_sz, ...} pointing to an NVN2 code section and control section."""
    if len(d) < 0x68 or d[:4] != CGSB: return []
    _, bom, _, _, _, nvn_off = struct.unpack_from('<4sIHHIQ', d, 0)
    if bom != 0x00112233 or nvn_off + 0x50 > len(d) or d[nvn_off:nvn_off + 4] != b'NVN ':
        red(f'{label}: unsupported CGSB header')
    code_off, code_sz, ctl_off, ctl_sz = struct.unpack_from('<4Q', d, nvn_off + 0x10)
    ctl = span(d, ctl_off, ctl_sz, label)
    code = span(d, code_off, code_sz, label)
    if not nvn2_ctl(ctl): red(f'{label}: CGSB control section is not NVN2')
    st = nvn2_stage(ctl, code)
    if not st: red(f'{label}: CGSB shader stage unknown')
    if why := check(label, st, ctl, code): red(f'{label}: {why}')
    return [(label, st, ctl, code)]

def cgsb_scan(d, label):
    """Embedded CGSB NVN2 shaders in a code module (ELDEN RING Tarnished Edition: two fallback shaders near the end of main)."""
    out, pos = [], 0
    sig = b'CGSB\x33\x22\x11\x00'
    while (p := d.find(sig, pos)) >= 0:
        pos = p + 4
        if p + 0x68 > len(d): break
        nvn_off = struct.unpack_from('<Q', d, p + 0x10)[0]
        if nvn_off != 0x18 or d[p + nvn_off:p + nvn_off + 4] != b'NVN ': continue
        code_off, code_sz, ctl_off, ctl_sz = struct.unpack_from('<4Q', d, p + nvn_off + 0x10)
        end = max(code_off + code_sz, ctl_off + ctl_sz)
        if end <= len(d) - p:
            out += cgsb_shader(d[p:p + end], f'{label}#CGSB@{p:#x}')
    return out

def dcx_bnd4_shaders(d, label, out):
    """FromSoftware's Switch 2 shader bundles (.shaderbnd.dcx and .shaderbdlebnd.dcx): DCX (DFLT or KRAK) wrapping a BND4 of CGSB NVN2 shaders or nested BND4 (.shaderbdle) archives."""
    d = undcx(d, label)
    if d[:4] != BND4: return
    for nm, b in bnd4_members(d, label):
        if b[:4] == BND4:
            for snm, sb in bnd4_members(b, f'{label}/{nm}'):
                if sb[:4] == CGSB: out += cgsb_shader(sb, f'{label}/{nm}/{snm}')
                elif sb[:4] == GLSLC_MAGIC: out += glslc_shaders(sb, f'{label}/{nm}/{snm}')
        elif b[:4] == CGSB:
            out += cgsb_shader(b, f'{label}/{nm}')
        elif b[:4] == GLSLC_MAGIC:
            out += glslc_shaders(b, f'{label}/{nm}')

def bnd3_members(d, label):
    """FromSoftware's BND3 archive: 'BND3', 8 bytes of version, u8 format, u8 big-endian, u8 bit-big-endian, u8 0, i32 count, i32 header end, 8 bytes 0, then count 28-byte entries {u8 flags, 3 bytes 0,
    i32 length, u64 offset, i32 ID, u32 name offset, i32 unpacked length} (the formats Dark Souls Remastered uses, 0x5c and 0x7c: 64-bit offsets, IDs, names and the unpacked length). Names are
    Shift JIS paths ('N:\\FRPG\\Source\\Shader\\…') or base names. → (name, data) of each entry"""
    if d[12] not in (0x5c, 0x7c) or d[13]: red(f'{label}: BND3 format {d[12]:#x}, big-endian {d[13]}: only formats 0x5c and 0x7c, little-endian, are known')
    for i in range(struct.unpack_from('<i', d, 0x10)[0]):
        _, n, off, _, nm, usz = struct.unpack_from('<B3xiQiIi', d, 0x20 + 28 * i)
        if n != usz: red(f'{label}: BND3 entry {i} is compressed ({n:#x} of {usz:#x} bytes)')
        name = d[nm:d.index(b'\0', nm)].decode('shift-jis', 'replace').replace('\\', '/')
        yield name.split('/Source/', 1)[-1], d[off:off + n]

def bdt_shaders(path, rel, ents, out):
    """Dark Souls Remastered's shaders: GLSLC outputs, one per BND3 entry ('.vpo' vertex, '.fpo' pixel; 3,225 in six DCX-compressed BND3 archives in dvdbnd0.bdt, 3,088 of them the
    FLVER material shaders). The engine combines vertex and pixel shaders per draw, so they are paired as single-stage programs (separable_pairs)"""
    from romfs import mmap
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        for h, off, n in ents:
            label = f'/{rel}#{h:08x}'; d = m[off:off + n]
            if d[:4] == DCX: d = undcx(d, label)
            if d[:4] != BND3 or b'\x91\x68\x86\x19' not in d: continue   # the game's other BND3 archives use other formats (0x78) and hold no shaders
            for nm, b in bnd3_members(d, label):
                if b[:4] == b'\x91\x68\x86\x19': out.extend(glslc_shaders(b, f'{label}/{nm}'))

class LzxError(Exception): pass

# MonoGame's compressed XNB (Stardew Valley: 3,535 of its 3,549 .xnb files): ContentManager.cs knows
# ContentCompressedLzx = 0x80 and ContentCompressedLz4 = 0x40 (XNA's LZX flag was 0x40, MonoGame's own writer
# uses these). The LZX is as XMemCompress writes it: a CHMLib-style LZX decoder (jedwing/CHMLib src/lzx.c, from
# cabextract) with a 2^16 window, inside XNB block framing (MonoGame's LzxDecoderStream): each block is two
# bytes, 0xff then the u16be output and input sizes, or the u16be input size with an 0x8000 output. The LZ4 is
# one raw LZ4 block (its Lz4DecoderStream)
LZX_EXTRA = (0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13, 14, 14,
             15, 15, 16, 16, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17, 17)
LZX_BASE = (0, 1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 1536, 2048, 3072,
            4096, 6144, 8192, 12288, 16384, 24576, 32768, 49152, 65536, 98304, 131072, 196608, 262144, 393216,
            524288, 655360, 786432, 917504, 1048576, 1179648, 1310720, 1441792, 1572864, 1703936, 1835008, 1966080, 2097152)

def _lzx_table(nsyms, nbits, length):
    """make_decode_table: a huffman lookup table out of canonical code lengths (David Tritscher's, as in cabextract)"""
    table = [0] * ((1 << nbits) + nsyms * 2)
    pos, bit_num, table_mask = 0, 1, 1 << nbits
    bit_mask = table_mask >> 1
    next_symbol = bit_mask
    while bit_num <= nbits:
        for sym in range(nsyms):
            if length[sym] == bit_num:
                leaf = pos
                pos += bit_mask
                if pos > table_mask: raise LzxError('decode table overrun')
                for i in range(leaf, pos): table[i] = sym
        bit_mask >>= 1; bit_num += 1
    if pos != table_mask:
        for sym in range(pos, table_mask): table[sym] = 0
        pos <<= 16; table_mask <<= 16; bit_mask = 1 << 15
        while bit_num <= 16:
            for sym in range(nsyms):
                if length[sym] == bit_num:
                    leaf = pos >> 16
                    for fill in range(bit_num - nbits):
                        if table[leaf] == 0:
                            table[next_symbol << 1] = 0
                            table[(next_symbol << 1) + 1] = 0
                            table[leaf] = next_symbol; next_symbol += 1
                        leaf = table[leaf] << 1
                        if (pos >> (15 - fill)) & 1: leaf += 1
                    table[leaf] = sym
                    pos += bit_mask
                    if pos > table_mask: raise LzxError('decode table overflow')
            bit_mask >>= 1; bit_num += 1
    if pos != table_mask and any(length[:nsyms]): raise LzxError('a bad or incomplete huffman table')
    return table

class LzxState:
    """The decoder state, which lives for the whole XNB: the ring window, the LRU offsets and the block in progress"""
    def __init__(self, window_bits=16):
        self.window_size = 1 << window_bits
        self.window = bytearray(self.window_size)
        self.posn = 0
        self.R0 = self.R1 = self.R2 = 1
        self.main_elements = 256 + ((window_bits << 1) << 3)   # position slots: window<<1
        self.header_read = False
        self.block_type = 0
        self.block_remaining = 0
        self.intel_filesize = 0
        self.intel_curpos = 0
        self.intel_started = False
        self.frames_read = 0
        self.main_len = bytearray(256 + 50 * 8 + 64)   # + LZX_LENTABLE_SAFETY: deltas are applied to them across blocks
        self.length_len = bytearray(249 + 1 + 64)
        self.main_tbl = self.length_tbl = self.al_tbl = None   # an LZX block can span XNB frames, so the tables persist with the state
        self.al_len = None
        self.d = b''
        self.ip = 0
        self.bb = 0
        self.bl = 0

    def _ensure(self, n):
        while self.bl < n:
            self.bb = (self.bb << 16) | (self.d[self.ip] | (self.d[self.ip + 1] << 8) if self.ip + 1 < len(self.d) else 0)   # a 16-bit overread past the block end is allowed, as in the C code
            self.bl += 16; self.ip += 2

    def _remove(self, n): self.bl -= n; self.bb &= (1 << self.bl) - 1

    def _read(self, n):
        self._ensure(n)
        v = self.bb >> (self.bl - n)
        self._remove(n)
        return v

    def _huffsym(self, table, nbits, maxsyms, lens):
        self._ensure(16)
        i = table[self.bb >> (self.bl - nbits)]
        if i >= maxsyms:
            k = 0
            while True:
                if self.bl - nbits - 1 - k < 0: raise LzxError('a huffman code longer than the bitstream')
                i = (i << 1) | ((self.bb >> (self.bl - nbits - 1 - k)) & 1)
                k += 1
                i = table[i]
                if i < maxsyms: break
        self._remove(lens[i])
        return i

    def _read_lens(self, lens, first, last):
        pre_len = [self._read(4) for _ in range(20)]
        pre = _lzx_table(20, 6, pre_len)
        x = first
        while x < last:
            z = self._huffsym(pre, 6, 20, pre_len)
            if z == 17:
                y = self._read(4) + 4
                while y: lens[x] = 0; x += 1; y -= 1
            elif z == 18:
                y = self._read(5) + 20
                while y: lens[x] = 0; x += 1; y -= 1
            elif z == 19:
                y = self._read(1) + 4
                z = self._huffsym(pre, 6, 20, pre_len)
                z = lens[x] - z
                if z < 0: z += 17
                while y: lens[x] = z; x += 1; y -= 1
            else:
                z = lens[x] - z
                if z < 0: z += 17
                lens[x] = z; x += 1

    def decompress(self, src, outlen):
        self.d, self.ip, self.bb, self.bl = src, 0, 0, 0
        togo = outlen
        if not self.header_read:
            if self._read(1):
                self.intel_filesize = (self._read(16) << 16) | self._read(16)
            self.header_read = True
        while togo > 0:
            if self.block_remaining == 0:
                if self.block_type == 3:   # after an uncompressed block the bitstream returns to a byte boundary
                    if self.block_length & 1: self.ip += 1
                    self.bb = 0; self.bl = 0
                self.block_type = self._read(3)
                self.block_remaining = self.block_length = (self._read(16) << 8) | self._read(8)
                al_table = pre = None
                if self.block_type == 2:
                    self.al_len = [self._read(3) for _ in range(8)]
                    self.al_tbl = _lzx_table(8, 7, self.al_len)
                if self.block_type in (1, 2):
                    self._read_lens(self.main_len, 0, 256)   # the lengths are deltas against the previous block's, so they persist
                    self._read_lens(self.main_len, 256, self.main_elements)
                    self.main_tbl = _lzx_table(256 + 50 * 8, 12, self.main_len)
                    if self.main_len[0xE8]: self.intel_started = True
                    self._read_lens(self.length_len, 0, 249)
                    self.length_tbl = _lzx_table(249 + 1, 12, self.length_len)
                elif self.block_type == 3:
                    self.intel_started = True
                    self._ensure(16)
                    if self.bl > 16: self.ip -= 2   # align the bitstream, as the C code does (the bits stay in the buffer)
                    self.R0 = int.from_bytes(self.d[self.ip:self.ip + 4], 'little'); self.ip += 4
                    self.R1 = int.from_bytes(self.d[self.ip:self.ip + 4], 'little'); self.ip += 4
                    self.R2 = int.from_bytes(self.d[self.ip:self.ip + 4], 'little'); self.ip += 4
                else: raise LzxError(f'block type {self.block_type}')
            if self.ip > len(self.d) and (self.ip > len(self.d) + 2 or self.bl < 16): raise LzxError('the block ended early')
            this_run = min(self.block_remaining, togo)
            togo -= this_run
            self.block_remaining -= this_run
            self.posn &= self.window_size - 1
            if self.posn + this_run > self.window_size: raise LzxError('a run straddles the window')
            posn = self.posn
            if self.block_type == 3:
                if self.ip + this_run > len(self.d): raise LzxError('the uncompressed block runs past the block')
                self.window[posn:posn + this_run] = self.d[self.ip:self.ip + this_run]
                self.ip += this_run; posn += this_run
            else:
                main, length, al_table, al_len = self.main_tbl, self.length_tbl, self.al_tbl, self.al_len
                while this_run > 0:
                    main_element = self._huffsym(main, 12, 256 + 50 * 8, self.main_len)
                    if main_element < 256:
                        self.window[posn] = main_element; posn += 1; this_run -= 1
                        continue
                    main_element -= 256
                    match_length = main_element & 7
                    if match_length == 7:
                        match_length += self._huffsym(length, 12, 249 + 1, self.length_len)
                    match_length += 2
                    match_offset = main_element >> 3
                    if match_offset > 2:
                        if self.block_type == 2:
                            extra = LZX_EXTRA[match_offset]
                            match_offset = LZX_BASE[match_offset] - 2
                            if extra > 3:
                                extra -= 3
                                match_offset += (self._read(extra) << 3) + self._huffsym(al_table, 7, 8, al_len)
                            elif extra == 3:
                                match_offset += self._huffsym(al_table, 7, 8, al_len)
                            elif extra > 0:
                                match_offset += self._read(extra)
                            else:
                                match_offset = 1
                        else:
                            if match_offset != 3:
                                match_offset = LZX_BASE[match_offset] - 2 + self._read(LZX_EXTRA[match_offset])
                            else:
                                match_offset = 1
                        self.R2, self.R1, self.R0 = self.R1, self.R0, match_offset
                    elif match_offset == 0: match_offset = self.R0
                    elif match_offset == 1: match_offset = self.R1; self.R1, self.R0 = self.R0, match_offset
                    else: match_offset = self.R2; self.R2, self.R0 = self.R0, match_offset
                    posn += match_length
                    if posn > self.window_size: raise LzxError('a match overruns the window')
                    this_run -= match_length
                    src = posn - match_length - match_offset
                    if src < 0: src += self.window_size
                    if match_offset >= match_length and src + match_length <= self.window_size:
                        self.window[posn - match_length:posn] = self.window[src:src + match_length]
                    else:
                        w = self.window; dst = posn - match_length
                        for i in range(match_length): w[dst + i] = w[(src + i) % self.window_size]
            self.posn = posn
        start = self.posn - outlen if self.posn else self.window_size - outlen
        out = bytes(self.window[start:self.posn or self.window_size])
        self.frames_read += 1
        if self.frames_read <= 32768 and self.intel_filesize != 0:   # the Intel E8 transform
            if outlen <= 6 or not self.intel_started:
                self.intel_curpos += outlen
            else:
                data = bytearray(out)
                curpos, filesize, pos, end = self.intel_curpos, self.intel_filesize, 0, outlen - 10
                self.intel_curpos = curpos + outlen
                while pos < end:
                    b = data[pos]; pos += 1
                    if b != 0xE8: curpos += 1; continue
                    abs_off = int.from_bytes(data[pos:pos + 4], 'little', signed=True)
                    if -curpos <= abs_off < filesize:
                        rel_off = abs_off - curpos if abs_off >= 0 else abs_off + filesize
                        data[pos:pos + 4] = (rel_off & 0xFFFFFFFF).to_bytes(4, 'little')
                    pos += 4
                    curpos += 5
                out = bytes(data)
        return out

def xnb_decompress(d, first_block=False):
    """The decompressed content of a compressed XNB (flags 0x80 LZX, 0x40 LZ4; the u32 at 6 is the file size,
    the u32 at 10 the decompressed size). first_block stops after the first LZX block: the reader names sit
    at the start of the content, so an effect file is recognized there without decompressing the rest"""
    dec_size = struct.unpack_from('<I', d, 10)[0]
    body = d[14:struct.unpack_from('<I', d, 6)[0]]
    if d[5] & 0x80:
        st = LzxState(16)
        out = bytearray(); p = 0
        while len(out) < dec_size:
            hi = body[p]; p += 1
            if hi == 0xFF:
                dst_size = (body[p] << 8) | body[p + 1]; src_size = (body[p + 2] << 8) | body[p + 3]; p += 4
            else:
                dst_size = 0x8000
                src_size = (hi << 8) | body[p]; p += 1
            if src_size == 0 or dst_size == 0: break
            out += st.decompress(body[p:p + src_size], dst_size)
            p += src_size
            if first_block: break
        return bytes(out)
    if d[5] & 0x40:
        return lz4_block(body, dec_size)
    return d[14:]

class _Rd:   # a little-endian reader over bytes, with .NET's BinaryReader strings (7-bit encoded length + UTF-8)
    def __init__(s, d, p): s.d, s.p = d, p
    def u8(s): s.p += 1; return s.d[s.p - 1]
    def i32(self) -> int:
        v: int = struct.unpack_from('<i', self.d, self.p)[0]
        self.p += 4
        return v
    def un(s, f): v = struct.unpack_from(f, s.d, s.p); s.p += struct.calcsize(f); return v[0] if len(v) == 1 else v
    def raw(s, n): s.p += n; return s.d[s.p - n:s.p]
    def str(s):
        n = sh = 0
        while True:
            b = s.u8(); n |= (b & 0x7f) << sh; sh += 7
            if b < 0x80: return s.raw(n)

MGFX = b'MGFX'
XNB_EXTENSIONS = ('.xnb', '.zxnb', '.xnz')
def mgfx_effect(d, p, label):
    """A MonoGame effect at d[p:] (Celeste: MonoGame for the Switch, its C# compiled to C++ by Sickhead's BRUTE; 13 in Content/Effects/*.xnb, whose XNB 'S' files are read by EffectReader,
    and SpriteBatch's in main): 'MGFX', u8 version 8, u8 profile, u32 effect key; the constant buffers {name, i16 size, u8 count, {u8 parameter, u16 offset} each}; the shaders {u8 vertex (1) or
    pixel (0), u32 length, the bytecode, u8 sampler count, {u8 type, u8 texture slot, u8 sampler slot, u8 has state (then 20 bytes of state), name, u8 parameter} each, u8 count + constant buffer
    indices, u8 count + attributes {name, u8 usage, u8 index, i16 location}}; the bytecode is u32 control length, the control section, u32 code length, the code area. Then the parameters and the
    techniques and passes, read to the end so that a misread shows: a pass names its vertex and pixel shader by index, 255 for none. → [(label, stage, ctl, code)], or None when the header is not
    version 5, 8 or 10's or its first shader is not an NVN one (four bytes 'MGFX' anywhere in a main).
    Version 5 (Bastion: MonoGame 3.0's EffectReader, 24 XNB files in Content/Effects and 7 .dx11.mgfxo files in Resources) has no effect key and no constant buffer names, each shader's
    bytecode is a whole GLSLC output of one stage, and its shaders are written in MonoGame's DirectX layout: no sampler names and no attribute list.
    Version 10 (MonoGame 3.8+, TMNT: Shredder's Revenge: 6 stock effects in main and 13 Content/Shaders/*.zxnb effects) widens the effect-level counts and indices (constant buffers, their
    parameter bindings, shaders, parameters, annotations, techniques, passes and pass shader indices, -1 for none) from u8 to i32 and ends with a trailing 'MGFX' signature."""
    ver = d[p + 4] if p + 5 <= len(d) else None
    if ver not in (5, 8, 10): return None
    v5, v10 = ver == 5, ver == 10
    xnb = label.lower().endswith(XNB_EXTENSIONS)
    r = _Rd(d, p + (6 if v5 else 10))
    def count() -> int: return r.i32() if v10 else r.u8()
    try:
        ncb = count()
        if not 0 <= ncb < 0x1000: return None
        for _ in range(ncb):
            if not v5: r.str()
            r.raw(2)
            npar = count()
            if not 0 <= npar < 0x10000: return None
            r.raw((6 if v10 else 3) * npar)
        nsh = count()
        if not 0 < nsh < 0x1000 or r.p + 13 > len(d): return None
        if d[r.p + 5:r.p + 9] != b'\x91\x68\x86\x19' if v5 else d[r.p + 9:r.p + 13] != CTL_MAGIC: return None   # the first shader's stage, length (and control length)
    except (IndexError, struct.error): return None
    def no_annotations():
        if count(): red(f'{label} MGFX @{p:#x}: annotations (MonoGame writes none)')
    out = []
    try:
        for i in range(nsh):
            vs, n = r.u8(), r.un('<I')
            if r.p + n > len(d):   # a shader whose length runs past the data: a stray 'MGFX' in other content, not an effect
                if xnb: red(f'{label} MGFX @{p:#x}: shader {i} claims {n:#x} bytes past the end of the file')
                return None
            bc = r.raw(n)
            if v5:
                g = glslc_shaders(bc, f'{label} MGFX @{p:#x} shader {i}', need=False)
                if vs > 1 or len(g) != 1 or bc[:4] != b'\x91\x68\x86\x19' or struct.unpack_from('<I', bc, 0x44)[0] != n: red(f'{label} MGFX @{p:#x} shader {i}: {n:#x} bytes, not one GLSLC output of one stage')
                (_, st, ctl, code), = g
            else:
                nctl = struct.unpack_from('<I', bc, 0)[0]; ncode = struct.unpack_from('<I', bc, 4 + nctl)[0] if 8 + nctl <= n else -1
                if vs > 1 or 8 + nctl + ncode != n: red(f'{label} MGFX @{p:#x} shader {i}: {n:#x} bytes, not a control section and a code area')
                ctl, code = bc[4:4 + nctl], bc[8 + nctl:]
                st = sph_stage(code) if code[:4] == GFX_MAGIC else None
            why = check(label, st, ctl, code) if st == ('ps', 'vs')[vs] else f'the SPH stage is {st}, the effect says {("pixel", "vertex")[vs]}'
            if why: red(f'{label} MGFX @{p:#x} shader {i}: {why}')
            out.append((f'{label}#MGFX@{p:#x}#{i}', st, ctl, code))
            for _ in range(r.u8()):
                r.raw(3)
                if r.u8(): red(f'{label} MGFX @{p:#x} shader {i}: a sampler state (none in the version 5 effects seen)') if v5 else r.raw(20)   # address u / v / w, border colour, filter, max anisotropy, max mip level, mip LOD bias
                if not v5: r.str()
                r.u8()
            r.raw(r.u8())
            if not v5:
                for _ in range(r.u8()): r.str(); r.raw(4)
        def params():   # {u8 class, u8 type, name, semantic, annotations, u8 rows, u8 columns, elements, struct members, the value when it has neither} each → how many
            n = count()
            if not 0 <= n < 0x10000: red(f'{label} MGFX @{p:#x}: invalid parameter count {n}')
            for _ in range(n):
                typ = r.raw(2)[1]; r.str(); r.str(); no_annotations()
                rows, cols = r.u8(), r.u8()
                if params() + params(): continue
                if typ in (1, 2, 3): r.raw(4 * rows * cols)   # bool, int32, single
                elif typ == 4: r.str()
            return n
        params()
        none = -1 if v10 else 255
        ntech = count()
        if not 0 <= ntech < 0x1000: red(f'{label} MGFX @{p:#x}: invalid technique count {ntech}')
        for _ in range(ntech):   # techniques
            r.str(); no_annotations()
            npass = count()
            if not 0 <= npass < 0x1000: red(f'{label} MGFX @{p:#x}: invalid pass count {npass}')
            for _ in range(npass):   # passes: name, annotations, vertex / pixel shader index, then the blend, depth-stencil and rasterizer states when present
                r.str(); no_annotations(); v, f = count(), count()
                if v != none and not 0 <= v < len(out) or f != none and not 0 <= f < len(out): red(f'{label} MGFX @{p:#x}: a pass names shader {v} / {f} of {len(out)}')
                for n in (18, 25, 12):
                    if r.u8(): r.raw(n)
        if v10 and r.raw(4) != MGFX: red(f'{label} MGFX @{p:#x}: missing trailing MGFX signature at {r.p - 4:#x}')
    except (IndexError, struct.error):
        red(f'{label} MGFX @{p:#x}: effect is truncated at {r.p:#x} (size {len(d):#x})')
    # in Bastion's 24 XNB files the length in front of 'MGFX' (EffectReader reads that many bytes) runs to the file's end, about 0xff0 bytes past the effect, all zeros
    if r.p > len(d) or xnb and d[r.p:].strip(b'\0'): red(f'{label} MGFX @{p:#x}: the effect ends at {r.p:#x}, the file at {len(d):#x}')
    return out

def _xnb_varint(buf, pos):
    """Read a non-negative .NET 7-bit encoded int at buf[pos:] → (value, next_pos), (None, pos) if short, or (-1, pos) if malformed."""
    val = sh = 0
    while pos < len(buf):
        b = buf[pos]; pos += 1
        val |= (b & 0x7f) << sh
        if b < 0x80: return val, pos
        sh += 7
        if sh >= 35: return -1, pos
    return None, pos

def _xnb_has_effect_reader(d):
    """Whether an uncompressed XNB buffer (with or without its 10-byte XNB header) lists an .EffectReader in its type reader table."""
    if d[:3] == b'XNB':
        if len(d) < 11 or (d[4] == 5 and d[5] & 0xC0): return False
        pos = 10
    else:
        pos = 0
    n, pos = _xnb_varint(d, pos)
    if n is None or not 0 <= n <= 0x10000: return False
    for _ in range(n):
        ln, pos = _xnb_varint(d, pos)
        if ln is None or not 0 <= ln <= 0x10000 or pos + ln + 4 > len(d): return False
        if b'.EffectReader' in d[pos:pos + ln]: return True
        pos += ln + 4
    return False

def mgfx_shaders(d, label, offsets=None):
    out = []
    for at in ((m.start() for m in re.finditer(MGFX, d)) if offsets is None else offsets): out += mgfx_effect(d, at, label) or []
    if label.lower().endswith(XNB_EXTENSIONS) and (_xnb_has_effect_reader(d) or b'.EffectReader' in d[:0x200]) and not out:
        red(f'{label}: an XNB effect without an MGFX version 5, 8 or 10 effect of NVN shaders')
    return out

def deflated_xnb_effect(path, label):
    """Raw DEFLATE (.zxnb, TMNT) or a little-endian XNB size and a zlib stream (.xnz, Owlboy).
    Peek at the reader table and inflate only effects and internally compressed XNBs.
    Return b'' for other assets and None for an unrelated file with the same extension."""
    limit = max(GZIP_FLOOR, NEST * os.path.getsize(path))
    with open(path, 'rb') as f:
        expected = None
        if path.lower().endswith('.xnz'):
            prefix = f.read(6)
            if not _zlib_header(prefix, 4): return None
            expected = struct.unpack_from('<I', prefix)[0]
            f.seek(4)
        dec = zlib.decompressobj(zlib.MAX_WBITS if expected is not None else -zlib.MAX_WBITS)
        head = bytearray()
        def pull(need):
            while len(head) < need and not dec.eof and len(head) <= limit:
                want = min(need, limit + 1) - len(head)
                if dec.unconsumed_tail:
                    head.extend(dec.decompress(dec.unconsumed_tail, want))
                    continue
                chunk = f.read(4096)
                if not chunk: break
                head.extend(dec.decompress(chunk, want))
        def read_varint(pos):
            val = sh = 0
            while True:
                pull(pos + 1)
                if pos >= len(head): return None, pos
                b = head[pos]; pos += 1
                val |= (b & 0x7f) << sh
                if b < 0x80: return val, pos
                sh += 7
                if sh >= 35: return -1, pos
        try:
            pull(10)
        except zlib.error:
            return None
        if len(head) < 10 or head[:3] != b'XNB':
            return b''
        is_effect = head[4] == 5 and bool(head[5] & 0xC0)
        if not is_effect:
            try:
                n, pos = read_varint(10)
                if n is not None and 0 <= n <= 0x10000:
                    for _ in range(n):
                        ln, pos = read_varint(pos)
                        if ln is None or not 0 <= ln <= 0x10000: break
                        pull(pos + ln + 4)
                        if len(head) > limit: red(f'{label}: DEFLATE stream expands beyond its {limit:#x} byte budget')
                        if pos + ln > len(head):
                            if not dec.eof: red(f'{label}: truncated DEFLATE stream')
                            break
                        if b'.EffectReader' in head[pos:pos + ln]:
                            is_effect = True
                            break
                        pos += ln + 4
            except zlib.error as e:
                red(f'{label}: invalid DEFLATE stream ({e})')
        if not is_effect:
            return b''
        out, total = [bytes(head)], len(head)
        try:
            if dec.unconsumed_tail:
                part = dec.decompress(dec.unconsumed_tail, limit - total + 1)
                out.append(part); total += len(part)
            while not dec.eof and total <= limit:
                chunk = f.read(65536)
                if not chunk: break
                part = dec.decompress(chunk, limit - total + 1)
                out.append(part); total += len(part)
            if total <= limit:
                part = dec.flush()
                out.append(part); total += len(part)
        except zlib.error as e:
            red(f'{label}: invalid DEFLATE stream ({e})')
        if total > limit: red(f'{label}: DEFLATE stream expands beyond its {limit:#x} byte budget')
        if not dec.eof: red(f'{label}: truncated DEFLATE stream')
        if expected is not None and total != expected:
            red(f'{label}: XNZ declares {expected} bytes, decoded {total}')
        return b''.join(out)

def rel_targets(img):
    """A module image's relative relocations: {slot: target}, both module offsets. RELA's R_AARCH64_RELATIVE entries (type 0x403) carry the target as their addend; DT_RELR (SDK 20, tag 36,
    size tag 35) packs slots whose own 8 bytes are the target: an even entry is a slot (the next slot follows it), an odd one a bitmap of the 63 slots after the last (as loader.c relr_apply)"""
    m = struct.unpack_from('<I', img, 4)[0]; o = m + struct.unpack_from('<i', img, m + 4)[0]; t = {}
    while o + 16 <= len(img):
        tag, v = struct.unpack_from('<qQ', img, o); o += 16
        if tag == 0: break
        t.setdefault(tag, v)
    out = {}
    for i in range(0, t.get(8, 0) if 7 in t else 0, 24):
        off, info, add = struct.unpack_from('<QQq', img, t[7] + i)
        if info & 0xffffffff == 0x403: out[off] = add
    nxt = 0
    for i in range(0, t.get(35, 0) if 36 in t else 0, 8):
        e = struct.unpack_from('<Q', img, t[36] + i)[0]
        if not e & 1: out[e] = struct.unpack_from('<Q', img, e)[0]; nxt = e + 8; continue
        for b in range(63):
            if e >> (b + 1) & 1: s = nxt + 8 * b; out[s] = struct.unpack_from('<Q', img, s)[0]
        nxt += 8 * 63
    return out

def adrp_targets(d, lo, hi):
    """Addresses in [lo, hi) that the code builds with adrp + add on the same register (the add within the next 8 instructions) → the offsets of those adds, all module offsets. Every word of
    the image is tried (a data word that decodes so only adds a candidate)"""
    w, out = memoryview(d)[:len(d) & ~3].cast('I'), collections.defaultdict(list)
    for i, x in enumerate(w):
        if x & 0x9f000000 != 0x90000000: continue
        rd = x & 31; page = (i * 4 & ~0xfff) + ((((x >> 5 & 0x7ffff) << 2 | x >> 29 & 3) << 44 >> 44) << 12)
        if not lo - 0x1000 <= page < hi: continue
        for j, y in enumerate(w[i + 1:i + 9]):
            if y & 0xffc00000 == 0x91000000 and y >> 5 & 31 == rd:
                t = page + (y >> 10 & 0xfff)
                if lo <= t < hi: out[t].append((i + 1 + j) * 4)
                break
    return out

SUMO_NX, NVNSH, SUMO_MUX = b'Ninty_NX' + bytes(8), b'NVNsh\0', b'MuxFDMR\x02'

def sumo_members(d, label):
    """Sumo's MuxFDMR v2: two buffer lengths at +24/+32, one or two zlib streams whose stored lengths start at +40."""
    if len(d) < 44: red(f'{label}: truncated MuxFDMR header')
    head, n = struct.unpack_from('<I', d, 8)[0], d[18]
    if d[17] != 2 or n not in (1, 2) or head != 44 + 4 * n or head > len(d): red(f'{label}: unsupported MuxFDMR layout')
    sizes = struct.unpack_from('<' + 'I' * n, d, 40)
    if head + sum(sizes) != len(d): red(f'{label}: MuxFDMR streams do not fit the file')
    import zlib
    for i, size in enumerate(sizes):
        expected = struct.unpack_from('<I', d, 24 + 8 * i)[0]
        z = zlib.decompressobj()
        raw = z.decompress(d[head:head + size], expected + 1)
        if not z.eof or z.unused_data or len(raw) != expected: red(f'{label}: MuxFDMR stream {i} length does not match its header')
        yield f'#MUX{i}', raw
        head += size

def sumo_program(d, base, size, co, ko, cn, kn, label, stage=None):
    if base < 0 or size < 0x34 or base + size > len(d) or cn < 0x760 or kn < 0x40 or min(co, ko) < 0x34 or max(co + cn, ko + kn) > size or not (co + cn <= ko or ko + kn <= co):
        red(f'{label}: shader ranges do not fit the container')
    ctl, code = d[base + co:base + co + cn], d[base + ko:base + ko + kn]
    st = glslc_stage(ctl, code)
    if not st or stage is not None and st != stage: red(f'{label}: invalid shader stage')
    why = check(label, st, ctl, code)
    if why: red(f'{label}: {why}')
    return label, st, ctl, code

def sumo_shaders(d, label, sumo_offsets=None, nvnsh_offsets=None):
    """Sumo's Ninty_NX descriptors use container-relative ranges and their own relative offset; NVNsh v1 stores one stage per record. As with Needle's, a magic whose container
    does not fit the data is a literal in executable code, not a container (the split reads main whole, where a stop would end it); a container that fits must be valid."""
    out = []
    for at in ((m.start() for m in re.finditer(re.escape(SUMO_NX), d)) if sumo_offsets is None else sumo_offsets):
        r = at - 0x30
        if r < 0: continue
        base = r - struct.unpack_from('<Q', d, r + 0x28)[0]
        if base < 0 or r < base + 0x38: continue
        size = struct.unpack_from('<Q', d, base + 8)[0]
        if r + 0x40 > base + size or base + size > len(d): continue
        if struct.unpack_from('<I', d, base + 4)[0] != 1: red(f'{label}: unsupported Ninty_NX container version')
        co, ko, cn, kn = struct.unpack_from('<QQII', d, r)
        out.append(sumo_program(d, base, size, co, ko, cn, kn, f'{label}#SUMO@{r:#x}'))
    for h in ((m.start() for m in re.finditer(re.escape(NVNSH), d)) if nvnsh_offsets is None else nvnsh_offsets):
        if h + 0x34 > len(d) or not 0x34 <= struct.unpack_from('<I', d, h + 8)[0] <= len(d) - h: continue
        if struct.unpack_from('<H', d, h + 6)[0] != 1: red(f'{label}: unsupported NVNsh version')
        size, stage = struct.unpack_from('<I', d, h + 8)[0], struct.unpack_from('<I', d, h + 28)[0]
        if stage >= len(STAGES): red(f'{label}: invalid NVNsh stage {stage}')
        co, ko, kn, cn = struct.unpack_from('<4I', d, h + 32)
        out.append(sumo_program(d, h, size, co, ko, cn, kn, f'{label}#NVNSH@{h:#x}', STAGES[stage]))
    return out

def nvn_loose_spans(d):
    """Header spans of a loose .nvn program file: 16-byte {control length, control offset, code length, code offset} naming non-overlapping NVN control and code areas."""
    if len(d) < 0x14: return None
    cn, co, kn, ko = struct.unpack_from('<4I', d)
    if (cn < 0x760 or kn < 4 or co < 0x10 or ko < 0x10 or co + cn > len(d) or ko + kn > len(d)
            or not (co + cn <= ko or ko + kn <= co)):
        return None
    if d[co:co + 4] != CTL_MAGIC or d[ko:ko + 4] not in (GFX_MAGIC, CS_MAGIC): return None
    return cn, co, kn, ko

def nvn_loose(d, label):
    """A loose .nvn program file (Vengeance Hunters' RomFS files: textured_colored_vs.nvn and the *_fs.nvn beside it): a 16-byte header {control length, control offset, code length, code offset} names the control section and the code area that follow it."""
    spans = nvn_loose_spans(d)
    if spans is None: return []
    cn, co, kn, ko = spans
    ctl, code = d[co:co + cn], d[ko:ko + kn]
    st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code)
    if st is None or check(label, st, ctl, code): return []
    return [(f'{label}#NVN@{0:#x}', st, ctl, code)]

KIT = b'kit!'   # kit.MAGIC: KIT index files, and the tag of their jobs

def kit_jobs(files, parts=64):
    """Unravel TWO's KIT archives (kit.py): read only through their index, in ranges of members, the parts left out of the loose-file scan. Members are named only by hash, so every
    one is decoded and scanned (scan_blob: Phyre effects)"""
    import kit
    kits = []
    for p, r in files:
        if not p.lower().endswith('.kit'): continue
        with open(p, 'rb') as f: head = f.read(4)
        if head != KIT: continue
        try: kits.append((p, r, kit.entries(p)))
        except ValueError as e: red(str(e))
    jobs, paths = [], set()
    step = sum(e[3] for _, _, es in kits for e in es) / parts
    for p, r, es in kits:
        paths.add(p); paths.update(f'{p}.{e[1]}' for e in es)
        cur, size = [], 0
        for e in es:
            cur.append(e); size += e[3]
            if size >= step: jobs.append((p, r, (KIT, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (KIT, tuple(cur))))
    return jobs, paths

# MGS4's VPAK and Remedy's RFX v9 store the same unaligned NVN code/control pairs as Phyre effects.
ADJACENT_NVN_HEADERS = (b'VPAK\x03\x00\x01\x00', b'RFX \x09\x00\x00\x00')
ADJACENT_NVN_MAGICS = {h[:4] for h in ADJACENT_NVN_HEADERS}

def length_prefixed_code(d):
    """NVN code whose two lengths, the code's and its control section's, come right before it, within a file's first 0x20 bytes, with the control section right after the code
    fitting within d and naming the same code length (+0x704): FFX/X-2's loose programs (the code at +8) and Thumper's cache/shaders.nx, a 16-byte prefix and then stage records,
    each code, its control section and the stage's variable bindings (the code at +16; GitHub issue #4209). phyre_shaders reads both. MGS4's VPAK and Remedy's RFX lay their
    records out the same way behind a versioned header: they are read only in the versions ADJACENT_NVN_HEADERS names, so another version of them is not taken here either"""
    k = d.find(GFX_MAGIC, 8, 0x24)
    if k < 8 or d[:4] in ADJACENT_NVN_MAGICS: return False
    kn, cn = struct.unpack_from('<II', d, k - 8)
    c = k + kn
    return kn >= 0x80 and cn >= 0x760 and c + cn <= len(d) and d[c:c + 4] == CTL_MAGIC and struct.unpack_from('<I', d, c + 0x704)[0] == kn

PHYRE_STAGE_CLS = {
    'PShaderVertexProgram': 'vs',
    'PShaderFragmentProgram': 'ps',
    'PShaderGeometryProgram': 'gs',
    'PShaderHullProgram': 'hs',
    'PShaderDomainProgram': 'ds',
    'PShaderComputeProgram': 'cs',
}


def phyre_cluster_shaders(d, label):
    """PhyreEngine NVN RYHP clusters (Metalhead's Super Mega Baseball 3 .mt archives): concatenated RYHP (' NVN') clusters whose PShader*Program instance lists store each
    stage's control blob (u32 size at +0, 16-byte aligned) followed by its code area (u32 size at +5; headerless for compute)."""
    out, pos, n = [], 0, len(d)
    while True:
        base = d.find(b'RYHP', pos)
        if base < 0 or base + 0x5c > n:
            break
        _, hdr_sz, ns_sz, plat, ilist_cnt = struct.unpack_from('<5I', d, base)
        if plat != 0x4e564e20 or hdr_sz < 0x5c or base + hdr_sz + ns_sz > n:
            pos = base + 4
            continue
        ns_off = base + hdr_sz
        if ns_sz < 32:
            pos = base + 4
            continue
        ns_magic, _, n_types, n_classes, n_members, str_sz, _, _ = struct.unpack_from('<8I', d, ns_off)
        if ns_magic != 0x01020304:
            pos = base + 4
            continue
        cls_off = ns_off + 32 + n_types * 4
        str_off = cls_off + n_classes * 36 + n_members * 24
        ilist_off = ns_off + ns_sz
        if str_off + str_sz > ilist_off or ilist_off + ilist_cnt * 36 > n:
            pos = base + 4
            continue
        cur = ilist_off + ilist_cnt * 36
        for i in range(ilist_cnt):
            cid, cnt, tot_sz, obj_sz, arr_sz = struct.unpack_from('<5I', d, ilist_off + i * 36)
            if cur + tot_sz > n:
                break
            if 1 <= cid <= n_classes and cnt > 0 and obj_sz <= tot_sz and arr_sz >= 0x760:
                _, cf1, cf2 = struct.unpack_from('<3I', d, cls_off + (cid - 1) * 36)
                if cf2 < str_sz and (name_end := d.find(b'\0', str_off + cf2, str_off + str_sz)) >= 0:
                    cname = d[str_off + cf2:name_end].decode('ascii', 'replace')
                    st = PHYRE_STAGE_CLS.get(cname)
                    if st and d[cur + obj_sz:cur + obj_sz + 4] == CTL_MAGIC:
                        obj_stride = cf1 & 0x0fffffff
                        if obj_stride < 9 or cnt * obj_stride > obj_sz:
                            red(f'{label}: {cname} stride {obj_stride} does not fit {obj_sz} bytes for {cnt} instances')
                        apos = cur + obj_sz
                        for j in range(cnt):
                            o = cur + j * obj_stride
                            ctl_blob_sz, = struct.unpack_from('<I', d, o)
                            code_sz, = struct.unpack_from('<I', d, o + 5)
                            ctl_aligned = (ctl_blob_sz + 15) & ~15
                            code_aligned = (code_sz + 15) & ~15
                            where = f'{label} {cname}[{j}]'
                            if ctl_blob_sz < 0x760 or code_sz < 8 or apos + ctl_aligned + code_sz > cur + tot_sz:
                                red(f'{where}: shader spans ({ctl_blob_sz:#x}, {code_sz:#x}) exceed instance array')
                            ctl_raw = d[apos:apos + ctl_blob_sz]
                            code = d[apos + ctl_aligned:apos + ctl_aligned + code_sz]
                            if ctl_raw[:4] != CTL_MAGIC:
                                red(f'{where}: missing NVN control magic at {apos:#x}')
                            cn, = struct.unpack_from('<I', ctl_raw, 0x20)
                            if cn < 0x760 or cn > ctl_blob_sz:
                                red(f'{where}: control length {cn:#x} exceeds blob {ctl_blob_sz:#x}')
                            ctl = ctl_raw[:cn]
                            if why := check(where, st, ctl, code):
                                red(f'{where}: {why}')
                            out.append((f'{label}#PHYRE@{apos:#x}', st, ctl, code))
                            apos += ctl_aligned + code_aligned
            cur += tot_sz
        pos = max(base + 4, cur)
    return out


def phyre_shaders(d, label):
    """Phyre's NVN code immediately precedes its control section, unaligned in RYHP effects; loose blobs also prefix their two lengths (FFX/X-2). Unravel TWO also has headerless compute code."""
    out = []
    for m in re.finditer(re.escape(CTL_MAGIC), d):
        c = m.start()
        if c + 0x708 > len(d): continue
        cn = struct.unpack_from('<I', d, c + 0x20)[0]
        kn = struct.unpack_from('<I', d, c + 0x704)[0]
        k = c - kn
        if k < 0 or kn < 0x80 or cn < 0x760 or c + cn > len(d): continue
        ctl, code = d[c:c + cn], d[k:c]
        st = glslc_stage(ctl, code)
        if st == 'cs' and code[:4] != CS_MAGIC and (d[:4] != b'RYHP' or CTL_MAGIC in code): continue
        if st and not check(label, st, ctl, code): out.append((f'{label}#PHYRE@{k:#x}', st, ctl, code))
    return out


def adjacent_shader(d, c, start=0, end=None, require_compute_exit=False):
    """An unreferenced control section's unique adjacent code area (TT Games, The Ezio Collection).
    Headerless compute neighbours can both pass the size checks. Only an EXIT
    in an instruction slot, not a scheduling word, distinguishes them. Leave
    ambiguous pairs out instead of hashing unrelated bytes as a shader.
    """
    end = len(d) if end is None else end
    if c < start or c + 0x760 > end: return None
    cn, kn = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
    if cn < 0x760 or c + cn > end or kn < 8: return None
    ctl, candidates = d[c:c + cn], []
    def has_exit(st, code):
        s = 0x100 if code[:4] == CS_MAGIC else 0   # as dmsh_build.py's compute header
        c1 = struct.unpack_from('<I', ctl, 0x700)[0]
        e = c1 if s < c1 <= len(code) else len(code)
        # Maxwell's control word has three 21-bit schedules and a zero
        # high bit (maxas, Control Codes). Misaligned metadata can contain
        # EXIT bytes too, but is not a stream of valid scheduling groups.
        return st == 'cs' and all(struct.unpack_from('<Q', code, i)[0] >> 63 == 0 for i in range(s, e - 7, 32)) and any(
            struct.unpack_from('<Q', code, i)[0] >> 52 == 0xe30 for i in range(s, e - 7, 8) if (i - s) % 32)
    aligned = (c + cn + 15) & ~15
    offs = [c + cn]
    if aligned != c + cn and not c & 3 and (not any(d[c + cn:aligned]) or d[aligned:aligned + 4] in (GFX_MAGIC, CS_MAGIC)):
        offs.append(aligned)
    offs.append(c - kn)
    for k in dict.fromkeys(offs):
        if k < start or k + kn > end: continue
        code = d[k:k + kn]
        if CTL_MAGIC in code: continue
        st = glslc_stage(ctl, code)
        if st == 'cs' and code[:4] != CS_MAGIC and (not any(code) or ((c & 3 or require_compute_exit) and not has_exit(st, code))): continue
        if st and not check('adjacent shader', st, ctl, code): candidates.append((k, st, ctl, code))
    if len(candidates) > 1:
        headed = [v for v in candidates if v[3][:4] in (GFX_MAGIC, CS_MAGIC)]
        if len(headed) == 1: return headed[0]
        candidates = [v for v in candidates if has_exit(v[1], v[3])]
    return candidates[0] if len(candidates) == 1 else None


def referenced_shader_copy(d, ctl, uses):
    """Source-bearing NVN control sections can be stored separately from the code copied into the program pool.
    Look near a reference to the control for ADRP/ADD of a headed shader of the assembly's stage.
    The build must pass that address as x1 and the exact code length as w2 to a direct call in the same straight-line sequence.
    Leave multiple possible sources unresolved.
    """
    if len(ctl) < 0x760: return None
    source = struct.unpack_from('<I', ctl, 0x14)[0]
    stage = {b'!!NVvp5.0': 'vs', b'!!NVfp5.0': 'ps'}.get(ctl[source:source + 9])
    if not stage: return None
    size = struct.unpack_from('<I', ctl, 0x704)[0]
    if not 0 < size <= 0xffff: return None

    def branches(ins):
        return (ins & 0x7c000000 == 0x14000000                       # B / BL
                or ins & 0xfe000000 == 0xd6000000                   # BR / BLR / RET and authenticated forms
                or ins & 0xff000010 == 0x54000000                   # B.cond
                or ins & 0x7e000000 in (0x34000000, 0x36000000))    # CBZ / CBNZ / TBZ / TBNZ

    candidates = set()
    for use in uses:
        for pc in range(max(0, use - 0x34), min(len(d) - 8, use + 0x34), 4):
            page, add = struct.unpack_from('<II', d, pc)
            # ADRP x1 followed by ADD x1, x1, #offset (the copy source).
            if page & 0x9f00001f != 0x90000001 or add & 0xffc003ff != 0x91000021: continue
            delta = (page >> 5 & 0x7ffff) << 2 | page >> 29 & 3
            if delta & 0x100000: delta -= 0x200000
            addr = (pc & ~0xfff) + (delta << 12) + (add >> 10 & 0xfff)
            if addr < 0 or d[addr:addr + 4] != GFX_MAGIC: continue
            code = d[addr:addr + size]
            if sph_stage(code) != stage or check('referenced shader', stage, ctl, code): continue
            length = False
            for at in range(pc + 8, min(len(d) - 3, pc + 0x20), 4):
                ins = struct.unpack_from('<I', d, at)[0]
                if ins >> 26 == 0x25:  # BL with source and length still in the argument registers
                    lo, hi = sorted((use, at))
                    if length and not any(branches(word) for word, in struct.iter_unpack('<I', d[lo + 4:hi])): candidates.add(addr)
                    break
                if ins == (0x52800002 | size << 5): length = True   # MOV w2, #size
                elif ins & 0xffe0ffe0 == 0xaa0003e0 and (ins & 31) not in (1, 2): continue   # MOV Xd, Xn leaves the source and length intact
                elif ins & 0xffc003e0 == 0xf90003e0: continue   # STR Xt, [sp, #offset]
                elif ins & 31 > 2 and ins & 0xff000000 in (0x91000000, 0x8b000000): continue   # unrelated ADD
                else: break
    if len(candidates) != 1: return None
    k, = candidates
    return stage, ctl, d[k:k + size]


def glacier_embedded(d, label):
    """Glacier's quad vertex programs in main. The two code areas precede their
    controls in reverse order. Verify each pairing at the loader call, which
    takes code in x1, control in x2 and the control length in w3."""
    built = None
    for match in re.finditer(CTL_MAGIC + b'\xc9\0\0\0', d):
        c = k = match.start()
        pair = []
        for _ in range(2):
            if not nvn2_ctl(d[c:c + NVN2_KEY_CTL]): break
            nc, nk = struct.unpack_from('<I16xI', d, c + 0x30)
            if not NVN2_KEY_CTL <= nc <= 0xffff or c + nc > len(d) or not 0x80 <= nk <= k: break
            k -= nk
            ctl, code = d[c:c + nc], d[k:k + nk]
            if nvn2_stage(ctl, code) != 'vs': break
            if built is None: built = adrp_targets(d, 0, len(d))
            size_arg = 0x52800003 | nc << 5  # mov w3, #nc
            if not any(0 < q - p <= 16 and d[p] & 31 == 1 and d[q] & 31 == 2
                       and q + 24 <= len(d) and size_arg in struct.unpack_from('<5I', d, q + 4)
                       for p in built.get(k, ()) for q in built.get(c, ())): break
            pair.append((f'{label}#RAW@{c:#x}', 'vs', ctl, code))
            c += nc
        if len(pair) == 2: return pair
    return []


def raw_shaders(d, label, known=()):
    """Control sections in main that are in no GLSLC output and no BNSH file: a shader compiled offline whose control section and code area the code hands to nvnShaderData itself (Advance Wars 1+2:
    Re-Boot Camp, Unity 2020.2 with Bink 2: the movie player's 32: 2 vertex, 22 pixel and 8 compute shaders; without them its movies drew white). Most are 0x20-byte records in data {code area
    pointer, control section pointer, u32 code length, u32 control length} (two tables, main+0x49eae50 and +0x49fb5c0), found as two relocated slots, the second pointing at the control section and
    the first at a code area of the length its control +0x704 gives. Tomodachi Life's 0x28-byte records put the control pointer first, then the headed code pointer, a zero word, and the two
    lengths as u64s. The rest the code uses by address (main+0x1546b4c, +0x1547efc): adrp + add to the control section and to a code area it copies
    from, which lies right after the control section's own length (control +0x20, at 16-byte alignment) or right before it. Only a code area the code builds the address of is taken: both neighbours
    can look right, so the one whose address the code builds nearest to the control section's (within 1 KB) is taken: main+0x4a2c670 is a compute shader whose code is the 0x100 bytes before it (adds 0x20 apart,
    main+0x1548014 / +0x1548034); after it lies another vertex shader's code area, whose first 0x100 bytes pass the header and length checks, and that area is the vertex shader main+0x4a2d290 takes from
    before itself (main+0x1548358 / +0x1548374, 0x324 bytes from the first). Compute code areas have no header (SDK 10), so the stage is glslc_stage's, and a headerless one is checked by its length only, never
    across a control section. known: the control sections the other readers took from this main (Celeste's MonoGame effect in main holds some outside any GLSLC output or BNSH file), left out.
    TT Games and Assassin's Creed: The Ezio Collection also leave such pairs unreferenced (in The Ezio Collection's main, 232 shaders packed byte by byte, 164 starting off a 4-byte boundary and
    8 headerless compute): after the reference-based rules, adjacent_shader takes a unique neighbour, using an instruction-slot EXIT to distinguish headerless compute candidates (and requiring one for
    unaligned headerless compute).
    Diablo II: Resurrected's main holds 10 (3 vertex, 3 pixel, 4 compute; 9 distinct) in the record its SHAD containers hold (shad_record: a 0x14-byte header, the code area, the control section): the code points at
    the record's start, not at either section (main+0x88d270 builds the first with adrp + add; four are relocated pointers at main+0x20ff410 + 0x28 i), so a record whose header gives
    exactly this control section and the code area before it, referenced either way, gives that code area.
    A control section nothing references takes the code area that ends right at it, when that area has a header and exactly the length the control section gives (+0x704): the form Phyre's
    effects use (phyre_shaders), labelled as theirs. FINAL FANTASY XII THE ZODIAC AGE's main holds 23 PhyreEngine built-in programs so (main+0xfc3e13 to +0xfd5d88, among them the UI's and the
    cutscenes' composite passes), outside any RYHP container, 16 of them at unaligned addresses, and nothing in its code or data points at either part; without them its menus, dialogue icons and
    cutscene backgrounds drew nothing. An unaligned control section is taken only when adjacent or adjacent_shader finds its code area. References still decide first, so a neighbour that only looks right (Advance Wars above) is not taken"""
    def adjacent(c, start=0):   # the start of the headed code area of the control section's length that ends right at it, else None
        nctl, n = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
        k = c - n
        return k if n >= 0x80 and nctl >= 0x760 and c + nctl <= len(d) and k >= start and d[k:k + 4] in (GFX_MAGIC, CS_MAGIC) and CTL_MAGIC not in d[k:c] else None
    skip = []
    for m in re.finditer(b'\x91\x68\x86\x19', d):
        size, _, first, _ = glslc_layout(d, m.start())
        if (0 if first == 0xa8 else 0x760) < size <= len(d) - m.start(): skip.append((m.start(), m.start() + size))
    for m in re.finditer(b'BNSH\0\0\0\0', d): skip.append((m.start(), m.start() + struct.unpack_from('<I', d, m.start() + 0x1c)[0]))
    out, ctls = [], []
    for m in re.finditer(re.escape(CTL_MAGIC), d):
        c = m.start()
        if any(a <= c < b for a, b in skip): continue
        if nvn2_ctl(d[c:c + NVN2_KEY_CTL]):
            # Creation Engine also embeds individual NVN2 payloads in main. The
            # four FXP range words immediately precede the control, at any alignment.
            if c < 16: continue
            cn, kn = struct.unpack_from('<I16xI', d, c + 0x30)
            if cn < NVN2_KEY_CTL or not kn or c + cn + kn > len(d): continue
            if struct.unpack_from('<4I', d, c - 16) != (16, cn, 16 + cn, kn): continue
            ctl, code = d[c:c + cn], d[c + cn:c + cn + kn]
            st = glslc_stage(ctl, code)
            if st and ctl not in known and not check(label, st, ctl, code):
                out.append((f'{label}#RAW@{c:#x}', st, ctl, code))
            continue
        if (c + 0x708 <= len(d) and (not c & 3 or adjacent(c) is not None or adjacent_shader(d, c, start=c) is not None)
                and d[c:c + struct.unpack_from('<I', d, c + 0x20)[0]] not in known):
            ctls.append(c)
    if not ctls: return out
    rel, code_of, cset = rel_targets(d), {}, set(ctls)
    for s, c in rel.items():
        if c not in cset or c in code_of: continue
        n = struct.unpack_from('<I', d, c + 0x704)[0]
        if s - 8 in rel and s + 0xc <= len(d) and struct.unpack_from('<I', d, s + 8)[0] == n:
            code_of[c] = rel[s - 8]
        elif s + 0x28 <= len(d) and (k := rel.get(s + 8)) is not None and k >= 0 and d[k:k + 4] in (GFX_MAGIC, CS_MAGIC):
            nctl = struct.unpack_from('<I', d, c + 0x20)[0]
            if struct.unpack_from('<3Q', d, s + 0x10) == (0, nctl, n):
                code_of[c] = k
    built = adrp_targets(d, min(ctls) - 0x100000, max(ctls) + 0x100000) if any(c not in code_of for c in ctls) else {}
    targets = set(rel.values())
    prev_end = 0
    for c in ctls:
        nctl, n = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
        r = c - n - 0x14   # a SHAD record's start (shad_record), when this control section ends one
        if c not in code_of and r >= 0 and (r in targets or r in built) and shad_record(d, r, r + 0x14 + n + struct.unpack_from('<I', d, r + 4)[0]): code_of[c] = c - n
        ctl, why = d[c:c + nctl], 'no code area: no data record points at one, the code builds the address of none right after or right before it, and none of its length ends at it'
        near = lambda k: min(abs(a - b) for a in built[k] for b in built[c])   # how close the code builds this code area's address to the control section's
        for k in ([code_of[c]] if c in code_of else sorted((k for k in ((c + nctl + 15) & ~15, c - n) if k in built and c in built and near(k) < 0x400), key=near)):
            code = d[k:k + n]; st = glslc_stage(ctl, code) if k >= 0 and CTL_MAGIC not in code else None
            if st and not check(label, st, ctl, code):
                out.append((f'{label}#RAW@{c:#x}', st, ctl, code)); why = None
                prev_end = max(prev_end, k + len(code) if c <= k <= c + nctl + 16 else c + nctl)
                break
        if why and c not in code_of and (copied := referenced_shader_copy(d, ctl, built.get(c, ()))):
            out.append((f'{label}#RAW@{c:#x}', *copied)); why = None
            prev_end = max(prev_end, c + nctl)
        if why and c not in code_of and (k := adjacent(c, prev_end)) is not None:   # nothing references it: the code area that ends right at it (Phyre's form)
            code = d[k:c]; st = glslc_stage(ctl, code)
            if st and not check(label, st, ctl, code):
                out.append((f'{label}#PHYRE@{k:#x}', st, ctl, code)); why = None
                prev_end = max(prev_end, c + nctl)
        if why and c not in code_of and (v := adjacent_shader(d, c, prev_end)) is not None:
            k, st, ctl, code = v
            out.append((f'{label}#RAW@{c:#x}', st, ctl, code)); why = None
            prev_end = max(prev_end, k + len(code), c + nctl)
        if why: print(f'[RED] {label} control section @{c:#x}: {why}; left out', flush=True)
    return out

TTCZ, TTCN = b'ZCTT', b'NCTT'
def ttcz_chunks(d, at=0):
    """A Telltale 'ZCTT' block (a .ttarch2, or an entry of an 'NCTT' one): 'ZCTT', u32 version 0x10000, u32 chunk count n, then n + 1 u64 chunk offsets from the block's start (the first is the
    header's own length, 12 + 8 (n + 1)); each chunk is a raw deflate stream of 64 KB (the last one less). → the offsets, or None when the bytes at `at` are not such a block"""
    if d[at:at + 4] != TTCZ or d[at + 4:at + 8] != b'\0\0\1\0' or at + 12 > len(d): return None
    n = struct.unpack_from('<I', d, at + 8)[0]
    if not 0 < n < 1 << 20 or at + 12 + 8 * (n + 1) > len(d): return None
    offs = struct.unpack_from(f'<{n + 1}Q', d, at + 12)
    if offs[0] != 12 + 8 * (n + 1) or any(a >= b for a, b in zip(offs, offs[1:])) or at + offs[-1] > len(d): return None
    return offs

def ttcz_inflate(d, at, offs, first=None):
    return b''.join(zlib.decompress(d[at + offs[i]:at + offs[i + 1]], -15) for i in range(len(offs) - 1 if first is None else min(first, len(offs) - 1)))

def ttarch2_shaders(d, label):
    """Telltale's .ttarch2 archives (Sam & Max: The Devil's Playhouse, Switch, SDK 17): 'NCTT' (entries stored one after the other, each a 'ZCTT' block) or 'ZCTT' (the whole archive one block), inside
    it the archive proper ('4ATT', an entry table with the names). The effect pack (`SM3_nx_Shaders_mem.t3fxpack`, 42 MB deflated, 155 MB inflated; `ShadersPatch` is another) holds GLSLC shaders as bare
    records, in no BNSH and not aligned: [code area (control +0x704 bytes, magic 0x12345678 first, or headerless for a compute shader)] [u32 = the control section's length] [control section].
    Only archives whose entry table names a .t3fxpack are inflated: the others (textures, meshes, scripts) are ~1.5 GB of data with no shader in it"""
    ZPK = b'.t3fxpack'
    blocks = []
    if d[:4] == TTCZ:
        offs = ttcz_chunks(d)
        if offs: blocks = [(0, offs)]
    elif d[:4] == TTCN:
        at = 0
        while (at := d.find(TTCZ + b'\0\0\1\0', at)) >= 0:
            offs = ttcz_chunks(d, at)
            if offs: blocks.append((at, offs)); at += offs[-1]
            else: at += 4
    out = []
    head = d[:0x400] if d[:4] == TTCN else (ttcz_inflate(d, *blocks[0], first=1) if blocks else b'')
    if ZPK not in head and not (d[:4] == TTCN and any(ZPK in ttcz_inflate(d, a, o, first=1) for a, o in blocks[:1])): return out
    for at, offs in blocks:
        data = ttcz_inflate(d, at, offs)
        if d[:4] == TTCN and CTL_MAGIC not in data: continue
        for m in re.finditer(re.escape(CTL_MAGIC), data):
            c = m.start()
            if c < 8 or c + 0x708 > len(data): continue
            nctl, n = struct.unpack_from('<I', data, c + 0x20)[0], struct.unpack_from('<I', data, c + 0x704)[0]
            if struct.unpack_from('<I', data, c - 4)[0] != nctl or c - 4 < n or c + nctl > len(data): continue
            ctl, code = data[c:c + nctl], data[c - 4 - n:c - 4]
            st = glslc_stage(ctl, code)
            if st and not check(label, st, ctl, code): out.append((f'{label}#TTFX@{at:#x}+{c:#x}', st, ctl, code))
    return out

CPCK = b'CPCK'

def cry_lzss(src, n, label):
    """CryEngine's LZSS (Okumura's: a flag byte per 8 items, bit set = a literal, else a 12-bit position and a 4-bit length + 3 in a 4 KB ring that starts at 4078, filled with
    spaces) → n bytes. The fill matters: a record's first references reach into ring bytes nothing wrote yet, and with zeros there a shader came out with 0x00 where the game has 0x20
    (control +0x0c and +0x70c, or one byte of the code: another key, so "not in the shader map")"""
    ring, r, out, i, flags = bytearray(b' ' * 4096), 4078, bytearray(), 0, 0
    while len(out) < n and i < len(src):
        flags >>= 1
        if not flags & 0x100: flags = src[i] | 0xff00; i += 1
        if flags & 1:
            if i >= len(src): break
            out.append(src[i]); ring[r] = src[i]; r = (r + 1) & 4095; i += 1
        else:
            if i + 1 >= len(src): break
            pos, ln = src[i] | (src[i + 1] & 0xf0) << 4, (src[i + 1] & 0x0f) + 3; i += 2
            for k in range(ln):
                c = ring[(pos + k) & 4095]; out.append(c); ring[r] = c; r = (r + 1) & 4095
    if len(out) != n: red(f'{label}: LZSS gives {len(out)} of {n} bytes')
    return bytes(out)

def cpck_shaders(d, label):
    """CryEngine's shader cache files (.fxcb / .cfxb in Crysis 2 and 3 Remastered, Switch, Saber's port): 'CPCK', u32 version (10), u32 entry count, u32 directory offset; the directory has
    12 bytes an entry: u32 name hash, u32 size (low 24 bits; 0x80 in the top byte = compressed), u32 offset. A compressed entry is a u32 size and CryEngine's LZSS (cry_lzss). An entry holds one
    shader as a bare GLSLC record, no BNSH around it: the code area (magic 0x12345678 first, as long as the control section's +0x704) immediately before the control section (0x98761234)"""
    out = []
    if len(d) < 16: return out
    ver, n, diroff = struct.unpack_from('<3I', d, 4)
    if ver != 10 or not 16 <= diroff or diroff + 12 * n != len(d): return out   # another CPCK file with no such directory at its end (the caches' lookupdata.bin): no shaders
    for k in range(n):
        h, size, off = field(d, '<3I', diroff + 12 * k, label)
        size, packed = size & 0xffffff, size >> 31
        if off < 16 or off + size > diroff: red(f'{label}: CPCK entry {h:#010x} lies outside the data area')
        if packed and size < 4: red(f'{label}: compressed CPCK entry {h:#010x} is shorter than its 4-byte decoded size')
        e = cry_lzss(d[off + 4:off + size], field(d, '<I', off, label)[0], f'{label}#{h:08x}') if packed else d[off:off + size]
        for m in re.finditer(re.escape(CTL_MAGIC), e):
            c = m.start()
            if c + 0x708 > len(e): continue
            nctl, ncode = struct.unpack_from('<I', e, c + 0x20)[0], struct.unpack_from('<I', e, c + 0x704)[0]
            if not 0 < ncode <= c or c + nctl > len(e): continue
            ctl, code = e[c:c + nctl], e[c - ncode:c]
            st = glslc_stage(ctl, code)
            if st and not check(label, st, ctl, code): out.append((f'{label}#CPCK{h:08x}', st, ctl, code))
    return out

ONEPACK = b'ONEPACK\0'
def fb_field(d, t, i):
    """FlatBuffers: absolute offset of field i of the table at t, None when the field is absent"""
    vt = t - struct.unpack_from('<i', d, t)[0]
    if 4 + 2 * i >= struct.unpack_from('<H', d, vt)[0]: return None
    off = struct.unpack_from('<H', d, vt + 4 + 2 * i)[0]
    return t + off if off else None

def fb_vec(d, t, i):
    """FlatBuffers: (start, count) of the vector in field i"""
    p = fb_field(d, t, i)
    if p is None: return 0, 0
    p += struct.unpack_from('<I', d, p)[0]
    return p + 4, struct.unpack_from('<I', d, p)[0]

def fb_refs(d, t, i):   # the tables / strings a vector of offsets points at
    st, n = fb_vec(d, t, i)
    return [st + 4 * k + struct.unpack_from('<I', d, st + 4 * k)[0] for k in range(n)]

def fb_root(d, at=0): return at + struct.unpack_from('<I', d, at)[0]

def trpfs_jobs(files, parts=64):
    """Game Freak's Trinity engine (Pokémon Legends: Z-A): almost everything is in arc/data.trpfs, packs of files, with arc/data.trpfd as their index, both FlatBuffers. The descriptor's root table:
    0 file hashes [u64], 1 pack names [string], 2 file infos [{0 pack index u64}] (in file hash order), 3 pack infos [{0 pack size u64, 1 file count u64}]. The file system: 'ONEPACK\\0', u64 offset of its
    root table {0 pack name hashes [u64], 1 pack offsets [u64]}, each pack a table of its own at its offset. A pack is named through the first of its files listed in the descriptor (its own name hash is
    not a plain FNV-1a of the descriptor's name); packs with no file listed (e.g. files moved out to loose RomFS by a mod descriptor or trinity_steps.py) are skipped because the game cannot read them
    through this descriptor. → ([(path, rel, ((pack offset, pack name), …)), …] in about equal sizes, the paths taken)"""
    from romfs import mmap
    jobs, taken = [], set()
    for p, r in files:
        if not p.endswith('.trpfs') or not os.path.exists(p[:-1] + 'd'): continue
        with open(p, 'rb') as f:
            if f.read(8) != ONEPACK: continue
        with open(p[:-1] + 'd', 'rb') as f: fd = f.read()
        fr = fb_root(fd)
        hashes = struct.unpack_from(f'<{fb_vec(fd, fr, 0)[1]}Q', fd, fb_vec(fd, fr, 0)[0])
        names = [fd[s + 4:s + 4 + struct.unpack_from('<I', fd, s)[0]].decode() for s in fb_refs(fd, fr, 1)]
        pack_of = {h: struct.unpack_from('<Q', fd, fb_field(fd, t, 0))[0] if fb_field(fd, t, 0) is not None else 0 for h, t in zip(hashes, fb_refs(fd, fr, 2))}
        sizes = [struct.unpack_from('<Q', fd, sf)[0] if (sf := fb_field(fd, t, 0)) is not None else 0 for t in fb_refs(fd, fr, 3)]
        with open(p, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            sr = fb_root(d, struct.unpack_from('<Q', d, 8)[0]); st, n = fb_vec(d, sr, 1)
            packs, skipped = [], 0
            for off in struct.unpack_from(f'<{n}Q', d, st):
                pr = fb_root(d, off); h0 = fb_vec(d, pr, 0)
                known = next((h for h in struct.unpack_from(f'<{h0[1]}Q', d, h0[0]) if h in pack_of), None) if h0[1] else None
                if known is None: skipped += 1; continue
                i = pack_of[known]; packs.append((off, names[i], sizes[i]))
            if n and not packs: red(f'{r}: no pack has any file the descriptor lists')
            if skipped: print(f'{r}: skipped {skipped} pack(s) with no file listed in the descriptor', flush=True)
        cur, size, step = [], 0, sum(s for _, _, s in packs) / parts
        for off, name, s in sorted(packs):
            cur.append((off, name)); size += s
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
        taken |= {p, p[:-1] + 'd'}
    return jobs, taken

FB_CAS = 'Frostbite cas'
def frostbite_jobs(files, parts=64):
    """Frostbite (EA SPORTS FC 27): its shaders are the CompiledBytecode resources of the bundles (frostbite.resources), stored in the cas files. → ([(cas path, rel, (FB_CAS, ((offset,
    stored size, size, name), …))), …] in about equal stored sizes, the paths taken: every .toc and .cas file, which hold nothing a loose scan reads (31.8 GB in FC 27)"""
    import frostbite
    roots = {p[:-len('Data/layout.toc')] for p, _ in files if p.endswith(os.sep + os.path.join('Data', 'layout.toc'))}
    jobs, taken = [], set()
    for root in sorted(roots):
        if not frostbite.is_frostbite(root): continue
        res = frostbite.resources(root, frostbite.COMPILED_BYTECODE)
        rel_of = {p: r for p, r in files if p.startswith(root)}
        taken |= {p for p in rel_of if p.endswith(('.toc', '.cas'))}
        by_cas = collections.defaultdict(list)
        for (cas, off, stored), (size, name) in res.items(): by_cas[cas].append((off, stored, size, name))
        step = sum(stored for (_, _, stored) in res) / parts
        for cas in sorted(by_cas):
            cur, size_ = [], 0
            for e in sorted(by_cas[cas]):
                cur.append(e); size_ += e[1]
                if size_ >= step: jobs.append((cas, rel_of[cas], (FB_CAS, tuple(cur)))); cur, size_ = [], 0
            if cur: jobs.append((cas, rel_of[cas], (FB_CAS, tuple(cur))))
    return jobs, taken

def frostbite_shaders(path, rel, ents, out):
    """A range of one cas file's CompiledBytecode resources (frostbite_jobs), each decoded with the game's Oodle and read as one shader (frostbite.nvn_shader). Labels: /<cas>#<resource name>"""
    import frostbite
    from romfs import mmap
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for off, stored, size, name in ents:
            label = f'/{rel}#{name}'
            sh = frostbite.nvn_shader(frostbite.read(d, off, stored, size, oodle))
            if sh is None: print(f'[RED] {label}: a CompiledBytecode resource without a VNVN or 2NVN record; left out', flush=True); continue
            code, ctl = sh; st = glslc_stage(ctl, code)
            why = check(label, st, ctl, code) if st else 'no stage in the code area header'
            if why: print(f'[RED] {label}: {why}; left out', flush=True); continue
            out.append((label, st, ctl, code))

def idcl_jobs(files, parts=64):
    """Split IDCL shader members by decoded size. Unrelated resources are never read."""
    import idcl
    archives, jobs = [], []
    for path, rel in files:
        try:
            archives.append((path, rel, idcl.shaders(path)))
        except (OSError, ValueError) as error:
            jobs.append((path, rel, (idcl.MAGIC, None, str(error))))
    step = max(1, sum(size for _, _, entries in archives for _, _, _, size in entries) / parts)
    for path, rel, entries in archives:
        batch, size = [], 0
        for entry in entries:
            batch.append(entry)
            size += entry[3]
            if size >= step:
                jobs.append((path, rel, (idcl.MAGIC, batch)))
                batch, size = [], 0
        if batch:
            jobs.append((path, rel, (idcl.MAGIC, batch)))
    return jobs


def idcl_shaders(path, rel, entries):
    """Decode the renderer's resource members and read their GLSLC sections."""
    found = []
    with open(path, 'rb') as archive:
        for name, offset, stored, size in entries:
            label = f'/{rel}#{name}@{offset:#x}'
            archive.seek(offset)
            data = archive.read(stored)
            if len(data) != stored:
                red(f'{label}: truncated IDCL shader payload')
            if stored != size:
                data = oodle(data, size)
            if len(data) != size:
                red(f'{label}: IDCL shader payload length does not match its directory')
            if GLSLC_MAGIC in data:
                found.extend(glslc_shaders(data, label))
    return found


def idtech_res_jobs(files, heads):
    import idtech_res

    labels = dict(files)
    indexes, archives = {}, {}
    taken = set()
    for path, _ in files:
        if heads[path][:4] != idtech_res.MAGIC:
            continue
        stem, ext = os.path.splitext(path)
        if ext == '.index' and stem + '.resources' in labels:
            indexes.setdefault(stem, {})[0] = path
            archives.setdefault(stem, {})[0] = stem + '.resources'
        elif ext in ('.pindex', '.patch'):
            numbered = re.fullmatch(r'(.*)_([0-9]{3})', stem)
            base, number = (numbered[1], int(numbered[2])) if numbered else (stem, 1)
            if not number:
                continue
            table = indexes if ext == '.pindex' else archives
            table.setdefault(base, {})[number] = path

    jobs = []
    for stem, versions in sorted(indexes.items()):
        if 0 not in versions:
            continue
        paths = archives[stem]
        taken.update(versions.values())
        taken.update(paths.values())
        index = versions[max(versions)]
        entries = collections.defaultdict(list)
        try:
            for patch, *entry in idtech_res.shader_entries(index):
                if patch not in paths or heads[paths[patch]][:4] != idtech_res.MAGIC:
                    raise ValueError(f'RES shader references missing or invalid archive {patch}')
                entries[patch].append(entry)
        except (OSError, ValueError, struct.error) as error:
            jobs.append((index, labels[index], (idtech_res.MAGIC, None, str(error))))
            continue
        for patch, members in sorted(entries.items()):
            path = paths[patch]
            members.sort(key=lambda entry: entry[1])  # read each patch in file order
            jobs.append((path, labels[path], (idtech_res.MAGIC, members)))
    return jobs, taken


def idtech_res_shaders(path, rel, entries):
    from idtech_res import read_shader

    found = []
    with open(path, 'rb') as archive:
        for name, offset, stored, size in entries:
            label = f'/{rel}#{name}@{offset:#x}'
            try:
                data = read_shader(archive, offset, stored, size)
            except (ValueError, zlib.error) as error:
                red(f'{label}: {error}')
            found.extend(glslc_shaders(data, label))
    return found


FORGE, FORGE_DATA, ANVIL_CODE = b'scimitar\0', bytes.fromhex('33aafb5799fa0410'), b'GPUCODEONLY\0'
ANVIL_SBIN, ANVIL_NVN2 = b'SBIN', b'NVN2'
ANVIL_FORGE = 'Anvil forge'

def forge_entries(f, label):
    """The entries of a Ubisoft Anvil / Scimitar forge (forge.py)."""
    import forge
    f.seek(0)
    try: return forge.entries(f.read(), label)
    except ValueError as e: red(str(e))

def forge_jobs(files, parts=64):
    """Ubisoft Anvil / Scimitar forges (forge.py), split into jobs in index order (offset order for v28).
    → ([(forge path, rel, (ANVIL_FORGE, version, entries)), …] in about equal stored sizes, plus error jobs for unknown-version / damaged forges; the forges taken)"""
    import forge
    from romfs import mmap
    jobs, taken, ents = [], set(), []
    for p, r in files:
        if not p.endswith('.forge'): continue
        with open(p, 'rb') as f:
            h = f.read(13)
            if not forge.is_forge(h): continue
            taken.add(p)
            try:
                ver = forge.version(h, '/' + r)
                with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
                    es = forge.entries(d, '/' + r)
            except ValueError as e:
                jobs.append((p, r, (ANVIL_FORGE, None, str(e))))
                continue
            if ver == forge.ANVIL_V42_VERSION:
                es = sorted((off, size, fid) for off, size, fid, tid in es if tid == forge.ANVIL_V42_SHADER_TYPE)
                if not es: continue
            elif ver in forge.ANVIL_VERSIONS: es = sorted(es)
            ents.append((p, r, ver, es))
    if not ents: return jobs, taken
    step = sum(s for _, _, _, e in ents for _, s, _ in e) / parts
    for p, r, ver, e in ents:
        cur, size = [], 0
        for x in e:
            cur.append(x); size += x[1]
            if size >= step: jobs.append((p, r, (ANVIL_FORGE, ver, tuple(cur)))); cur, size = [], 0
        if cur: jobs.append((p, r, (ANVIL_FORGE, ver, tuple(cur))))
    return jobs, taken

def anvil_shaders(d, label):
    """Anvil's shader records (Immortals Fenyx Rising), in its material, UI and entity resources and in the loose ShaderDataNVN.bin: 'GPUCODEONLY\\0', u32 code area length, the code area,
    u32 control section length, the control section. Labels: <label>#GPUCODEONLY@<offset>"""
    out = []
    for m in re.finditer(re.escape(ANVIL_CODE), d):
        o = m.start(); where = f'{label}#GPUCODEONLY@{o:x}'
        n = field(d, '<I', o + 12, where)[0]; code = span(d, o + 16, n, where)
        k = field(d, '<I', o + 16 + n, where)[0]; ctl = span(d, o + 20 + n, k, where)
        if ctl[:4] != CTL_MAGIC: red(f'{where}: no control section after the {n:#x}-byte code area')
        st = glslc_stage(ctl, code)
        why = check(where, st, ctl, code) if st else 'no stage in the code area header'
        if why: red(f'{where}: {why}')
        out.append((where, st, ctl, code))
    return out

def anvil_nvn2_shaders(d, label, expected=None):
    """Anvil Switch 2 shader records (Assassin's Creed Shadows), in loose ShaderData.bin ('SBIN' v0x71) and in *_nvn.forge type 0x7af98a66 entries:
    'NVN2', u32 control length, u32 code length, u32 scratch size, the code area, then the NVN2 control section. Labels: <label>#ANVIL_NVN2@<offset>"""
    out, pos = [], 0
    while (o := d.find(ANVIL_NVN2, pos)) >= 0:
        if o + 16 > len(d): break
        clen, klen = struct.unpack_from('<II', d, o + 4)
        end = o + 16 + klen + clen
        if klen > 0 and clen >= NVN2_KEY_CTL and end <= len(d) and nvn2_ctl(d[o + 16 + klen:end]):
            where = f'{label}#ANVIL_NVN2@{o:x}'
            code = bytes(d[o + 16:o + 16 + klen])
            ctl = bytes(d[o + 16 + klen:end])
            st = nvn2_stage(ctl, code)
            why = check(where, st, ctl, code) if st else 'no stage in the NVN2 control or code header'
            if why: red(f'{where}: {why}')
            out.append((where, st, ctl, code))
            pos = end
        else:
            pos = o + 4
    if expected is not None and len(out) != expected:
        red(f'{label}: SBIN header counts {expected} NVN2 shaders, found {len(out)}')
    return out

def forge_shaders(path, rel, ver, ents, out):
    """Decode a range of Anvil / Scimitar forge entries. V27 stores BNSH in LZO1X blocks. V28 stores GPUCODEONLY records, v42 stores NVN2 records, and v25/v31 store adjacent control / code pairs, using Oodle."""
    import forge
    from romfs import mmap
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        if ver == forge.ANVIL_V42_VERSION:
            for off, size, fid in ents:
                label = f'/{rel}#{fid:x}'
                try: blobs = forge.read(d, off, size, oodle, label, version=ver)
                except ValueError as e: red(str(e))
                for b in blobs:
                    if ANVIL_NVN2 in b: out += anvil_nvn2_shaders(b, label)
        elif ver in forge.ANVIL_VERSIONS:
            for off, size, fid in ents:
                label = f'/{rel}#{fid:x}'
                try: blobs = forge.read(d, off, size, oodle, label, version=ver)
                except ValueError as e: red(str(e))
                for b in blobs:
                    if ANVIL_CODE in b: out += anvil_shaders(b, label)
        elif ver == forge.SCIMITAR_LZO_VERSION:
            for off, size, name in ents:
                label = f'/{rel}#SCIMITAR:{off:x}:{name}'
                try: blobs = forge.read(d, off, size, None, label, version=ver)
                except ValueError as e: red(str(e))
                for i, blob in enumerate(blobs):
                    if b'BNSH\0\0\0\0' not in blob: continue
                    found = []
                    scan_blob(blob, f'{label}/block{i}', found)
                    counts = collections.Counter(where for where, _, _, _ in found)
                    for where, stage, ctl, code in found:
                        # AC III and Liberation store one stage per BNSH. Only genuine multi-stage variations supply their own pairs.
                        if '#BNSH@' in where and counts[where] == 1:
                            source, variation = where.rsplit('#var', 1)
                            where = f'{source}#stage{variation}'
                        out.append((where, stage, ctl, code))
        else:
            for off, size, name in ents:
                label = f'/{rel}#SCIMITAR:{name}'
                try: blobs = forge.read(d, off, size, oodle, label, version=ver)
                except ValueError as e: red(str(e))
                for b in blobs:
                    found, bad = forge.nvn_shaders(b)
                    for c, why in bad: print(f'[RED] {label}@{c:#x}: {why}; left out', flush=True)
                    for c, ctl, code in found:
                        st = glslc_stage(ctl, code)
                        why = check(label, st, ctl, code) if st else 'no stage in the code area header'
                        if why: print(f'[RED] {label}@{c:#x}: {why}; left out', flush=True); continue
                        out.append((f'{label}@{c:#x}', st, ctl, code))

def smash_arc_jobs(files, parts=128):
    """Super Smash Bros. Ultimate's data.arc (17.6 GB, smash_arc.py): the game's current files, in ranges of about equal stored size. → ([(path, rel, entries), …], the paths taken)"""
    import smash_arc
    jobs, taken = [], set()
    for p, r in files:
        if not p.endswith('.arc'): continue   # only .arc files are opened (MT Framework's ARC archives share the extension, not the magic)
        with open(p, 'rb') as f:
            if f.read(8) != smash_arc.MAGIC: continue
        ents = smash_arc.files(p, regions=True); taken.add(p)   # every region's files: some effects exist only in other regions'
        cur, size, step = [], 0, sum(e[2] for e in ents) / parts
        for e in ents:
            cur.append(e); size += e[2]
            if size >= step: jobs.append((p, r, tuple(cur))); cur, size = [], 0
        if cur: jobs.append((p, r, tuple(cur)))
    return jobs, taken

def smash_arc_shaders(path, rel, ents, out):
    """Each file of a range scanned as a file of its own: GLSLC outputs in the SSBH shader databases ('HBSS' … 'RDHS', the .nushdb files: 41 in 13.0.5), BNSH in the effects ('EFFN') and the UI
    layout archives (SARC). Labels name the file by its format (an SSBH resource by its type, 'SHDR') and its path's hash40: /data.arc/SHDR#<hash40>"""
    from romfs import mmap
    import smash_arc
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for e in ents:
            if not e[3]: continue
            b = smash_arc.read(d, e)
            kind = b[0x13:0x0f:-1] if b[:4] == b'HBSS' else b[:4]
            label = f'/{rel}/{kind.decode("latin1") if kind.isalnum() else "data"}#{e[0]:010x}'
            n = len(out); scan_blob(b, label, out)
            if len(out) == n and b'\x91\x68\x86\x19' in b: out.extend(glslc_shaders(b, label, need=False))

_OODLE = None
_OODLE_FIN = None
def _oodle_close(p):
    """Close a DM_OODLE_SERVE host's pipes and reap it; a host that died before flush() leaves the request in stdin's buffer, so closing stdin can raise BrokenPipeError (or OSError EINVAL on Windows) while still closing the pipe."""
    for f in (p.stdin, p.stdout):
        if f and not f.closed:
            with suppress(OSError): f.close()
    p.wait()

def oodle_stop():
    global _OODLE, _OODLE_FIN
    if _OODLE_FIN is not None: _OODLE_FIN.cancel(); _OODLE_FIN = None
    if _OODLE is None: return
    p, err = _OODLE; _OODLE = None
    if p is not None: _oodle_close(p)
    err.close()

def oodle_ask(comp, n, *, legacy_lzna=False):
    """The game's own decoder: OodleLZ_Decompress (Trinity's packs are Oodle Mermaid, Pokémon Legends: Arceus's GFPAK entries Oodle Kraken, and Oodle is linked into main), or LZ5_decompress_safe (DRAGON QUEST XI S's legacy Unreal paks):
    one Mac host per worker process in its tool mode (dm/host/hle_oodle.c, DM_OODLE_SERVE), fed over a pipe. DM_OODLE_HOST = the host, DM_OODLE_MODULES = the rewritten modules it loads
    (the NSP script sets both for a game with Trinity packs, Oodle PKZ or GFPAK entries, Anvil / Scimitar forges, or legacy Unreal paks, profile_guess.py shader_sources). → (the decoded bytes or None, the host is gone)"""
    global _OODLE, _OODLE_FIN
    if _OODLE is None:
        import tempfile
        host, mods = os.environ.get('DM_OODLE_HOST'), os.environ.get('DM_OODLE_MODULES')
        if not host or not mods: red('Oodle- or LZ5-compressed game files: set DM_OODLE_HOST (the Mac host, make -C dm/host GAME=<id> dmhost) and DM_OODLE_MODULES (the rewritten modules) to decode them with the game\'s own decoder')
        err = tempfile.TemporaryFile()
        _OODLE = (subprocess.Popen([host, mods], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, env=dict(os.environ, DM_OODLE_SERVE='1')), err)
        _OODLE_FIN = Finalize(None, oodle_stop, exitpriority=0)
    p, err = _OODLE
    if p is None: return None, True
    try:
        request = n | (1 << 63) if legacy_lzna else n   # hle_oodle.c DM_OODLE_SERVE
        p.stdin.write(struct.pack('<QQ', len(comp), request)); p.stdin.write(comp); p.stdin.flush()
        got = struct.unpack('<Q', p.stdout.read(8))[0]
    except (OSError, struct.error):   # a host that has exited: BrokenPipeError on macOS, OSError EINVAL on Windows
        _oodle_close(p); _OODLE = (None, err)
        return None, True
    if got == n:
        body = p.stdout.read(n)
        if len(body) == n: return body, False
        _oodle_close(p); _OODLE = (None, err)
        return None, True
    return None, got != 0   # 0: the decoder refused the stream, and the host goes on

def oodle_said():   # what the host wrote so far
    assert _OODLE
    _OODLE[1].seek(0)
    return _OODLE[1].read().decode(errors='replace')

def oodle_red(comp, n) -> NoReturn:
    red(f'the game\'s decoder in the Mac host failed on a {len(comp)} → {n} byte stream; ---- host output ----\n' + oodle_said()[-3000:])

def oodle(comp, n, *, legacy_lzna=False):
    s, _ = oodle_ask(comp, n, legacy_lzna=legacy_lzna)
    if s is None: oodle_red(comp, n)
    return s

def oodle_supposed(comp, n):
    """A stream a blind scan only supposes (uepak.shader_map_entries): None when the decoder refuses it, or main has no decoder to refuse it (hle_oodle.c lzd_find: OCTOPATH TRAVELER's Unreal 4.18 links no
    Oodle). A host that is gone for any other reason is red, as it says nothing about the stream"""
    s, gone = oodle_ask(comp, n)
    if gone and 'no streaming decoder to find' not in oodle_said(): oodle_red(comp, n)
    return s

def trinity_shaders(path, rel, packs, out):
    """A range of Trinity packs (trpfs_jobs). Pack table: 0 file hashes [u64], 1 files [{1 compression i8 (3 = Oodle; stored otherwise), 2 level u8, 3 length u64, 4 data [u8]}]; each file is scanned like a loose one"""
    from romfs import mmap
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        for off, name in packs:
            pr = fb_root(d, off); hs = fb_vec(d, pr, 0)
            for k, t in enumerate(fb_refs(d, pr, 1)):
                c, ln = fb_field(d, t, 1), fb_field(d, t, 3)
                comp, n = (struct.unpack_from('<b', d, c)[0] if c is not None else 0), (struct.unpack_from('<Q', d, ln)[0] if ln is not None else 0)
                st, sz = fb_vec(d, t, 4)
                if comp == 3: data = oodle(d[st:st + sz], n)
                elif sz == n: data = d[st:st + sz]
                else: red(f'/{rel}#{name}: file {k} has compression {comp} ({sz} → {n} bytes), which is not known')
                scan_blob(data, f'/{rel}#{name}#{struct.unpack_from("<Q", d, hs[0] + 8 * k)[0]:016x}', out)

UE3_LZ4_VERSION = (727, 78)
UE3_LZ4_PACKAGE = UE3_TAG + struct.pack('<HH', *UE3_LZ4_VERSION)
UE3_DNBC_CACHE = b'BMSG' + struct.pack('<II', *UE3_LZ4_VERSION)


def ue3_body(d, label):
    """An Unreal Engine 3 package with its compressed chunks decoded: the summary, then chunks, each {tag, u32 block size, u32 compressed and raw size of the chunk, then per block a u32
    compressed and raw size} and the blocks (Batman: Arkham Knight: blocks of 0x20000 bytes, Oodle Mermaid, 8C 0A; a block stored whole has its two sizes equal). Zlib blocks are inflated here,
    the others go to the game's own decoder (oodle). Mortal Kombat 11 serializes the tag, sizes and block table as u64 instead of u32 (the tag's high word is zero).
    Whole-file-compressed packages (Arkham City BmGame.xxx) start with the first chunk and decode to a complete package. A package without chunks is returned as it is.
    Package revision 727/78 (BioShock Infinite) stores its compressed blocks as raw LZ4. A whole-file wrapper hides that revision inside its first block."""
    i = ue3_chunk_start(d)
    if i < 0: return d
    use_lz4 = d.startswith(UE3_LZ4_PACKAGE)
    out = [d[:i]]
    while i < len(d):
        if d[i:i + 4] != UE3_TAG or i + 16 > len(d):
            # Borderlands: Game of the Year Edition pads cooked packages to a 32 KiB boundary after the last chunk.
            if d.count(0, i) == len(d) - i: break
            red(f'{label}: no compressed chunk at {i:#x} (the chunks do not run to the end of the package)')
        wide = d[i:i + 8] == UE3_TAG + bytes(4)
        word, fmt = (8, '<QQ') if wide else (4, '<II')
        bs, cs, us = field(d, '<QQQ' if wide else '<III', i + word, f'{label} chunk at {i:#x}')
        if not bs: red(f'{label}: chunk at {i:#x} has block size 0')
        nb = (us + bs - 1) // bs; table = i + 4 * word; o = table + 2 * word * nb
        span(d, table, 2 * word * nb, f'{label} chunk at {i:#x} block table')
        start, raw = o, 0
        for k in range(nb):
            c, u = struct.unpack_from(fmt, d, table + 2 * word * k)
            if not c or u != min(bs, us - raw): red(f'{label}: chunk at {i:#x} block {k} has inconsistent sizes')
            blk = span(d, o, c, f'{label} chunk at {i:#x} block {k}')
            # RFC 1950: DEFLATE, a window no larger than 32 KiB, and the
            # CMF/FLG check bits. Smaller windows need not start with 0x78
            # (MK11's Tweakvars.xxx uses 0x28 0x15).
            is_zlib = len(blk) >= 2 and blk[0] & 0x0f == 8 and blk[0] >> 4 <= 7 and int.from_bytes(blk[:2], 'big') % 31 == 0
            if c == u:
                decoded = blk
            elif use_lz4:
                decoded = lz4_block(blk, u, where=label)
            elif is_zlib:
                decoded = zlib.decompress(blk)
            elif i == 0 and k == 0 and u <= 0x20000:
                # Only accept the wrapped format when LZ4 reconstructs its package signature.
                try: candidate = lz4_block(blk, u)
                except ValueError: candidate = b''
                decoded = candidate if candidate.startswith(UE3_LZ4_PACKAGE) else oodle(blk, u)
            else:
                decoded = oodle(blk, u)
            if len(decoded) != u: red(f'{label}: chunk at {i:#x} block {k} decoded to {len(decoded)} bytes, expected {u}')
            if i == 0 and k == 0:
                use_lz4 = decoded.startswith(UE3_LZ4_PACKAGE)
            out.append(decoded); o += c; raw += u
        if o - start != cs or raw != us: red(f'{label}: chunk at {i:#x} totals differ from its header')
        i = o
    return b''.join(out)

UE3_COMPACT_CTL_LEN = 0x880
UE3_COMPACT_HDR_LEN = 0x30
# Match the 6 zero bytes spanning ml's high half (u16 0) and the trailing u32 0 right before a Maxwell SPH type/version byte (0x41..0x65).
UE3_COMPACT_RE = re.compile(rb'\x00{6}[\x41-\x65]')

def _ue3_compact_template():
    """Fixed NVN control-section template built by UE3's compact shader loader (Batman: Arkham Asylum 1.0.1 main+0xcc6194) before per-shader metadata fields are written."""
    ctl = bytearray(UE3_COMPACT_CTL_LEN)
    ctl[:4] = CTL_MAGIC
    struct.pack_into('<5I', ctl, 0x04, 1, 0x10, 0x120, 0xb, 0x878)
    struct.pack_into('<I', ctl, 0x20, UE3_COMPACT_CTL_LEN)
    struct.pack_into('<Q', ctl, 0x6f0, UE3_COMPACT_CTL_LEN)
    struct.pack_into('<I', ctl, 0x708, UE3_COMPACT_HDR_LEN)
    struct.pack_into('<I', ctl, 0x790, 0x2a0035)
    struct.pack_into('<Q', ctl, 0x7c8, UE3_COMPACT_CTL_LEN)
    struct.pack_into('<I', ctl, 0x7e8, UE3_COMPACT_CTL_LEN)
    struct.pack_into('<I', ctl, 0x7f4, 0x0c)
    return bytes(ctl)

UE3_COMPACT_CTL = _ue3_compact_template()

def ue3_compact_build(region, meta):
    """Expand a versioned UE3 record into the NVN control section and code area. Arkham Asylum 1.0.1 (main+0xcc6194) uses metadata v1.
    Arkham City 1.0.2 (main+0xd88e58) also reads v2, which moves the stage and second-module fields and adds control fields at +0x71c, +0x72c and +0x828."""
    a256 = lambda n: (n + 0xff) & ~0xff
    version, csz, ksz, x0 = struct.unpack_from('<4I', meta)
    if version not in (1, 2): return None
    m = bytes(meta[:0x50]).ljust(0x50, b'\0')
    ctl = bytearray(UE3_COMPACT_CTL)
    ctl[0x70c:0x714] = m[0x0c:0x14]
    if version == 1:
        f724, gsz, x1, f794 = struct.unpack_from('<4I', m, 0x18)
        mod_header = UE3_COMPACT_HDR_LEN
        ctl[0x7d0:0x7e8] = m[0x28:0x40]
        flags = 0x14
    else:
        f724, = struct.unpack_from('<I', m, 0x1c)
        mod_header, gsz, x1, f794 = struct.unpack_from('<4I', m, 0x28)
        if gsz and not UE3_COMPACT_HDR_LEN <= mod_header < 0x100: return None
        ctl[0x71c:0x720] = m[0x14:0x18]
        ctl[0x72c:0x734] = m[0x20:0x28]
        ctl[0x7d0:0x7e8] = m[0x38:0x50]
        ctl[0x828] = m[0x1b]
        flags = 0x18
    if csz < 0x50 or (gsz and gsz < 0x50) or csz + ksz + gsz != len(region): return None
    c1_off = a256(csz)
    if c1_off != a256(UE3_COMPACT_HDR_LEN + csz): return None
    data_end = c1_off + a256(ksz)
    if gsz:
        mod1_off = data_end + mod_header
        code_total = a256(mod1_off + gsz)
        struct.pack_into('<6I', ctl, 0x748, mod_header, csz, x0, mod1_off, gsz, x1)
    else:
        code_total = data_end
    struct.pack_into('<4I', ctl, 0x6f8, csz, ksz, c1_off, code_total)
    struct.pack_into('<2I', ctl, 0x714, m[flags], 0x10000 if m[flags + 1] else 0)
    struct.pack_into('<I', ctl, 0x724, f724)
    struct.pack_into('<I', ctl, 0x734, m[flags + 2])
    struct.pack_into('<I', ctl, 0x794, f794)
    code = bytearray(code_total)
    code[:4] = GFX_MAGIC
    code[UE3_COMPACT_HDR_LEN:UE3_COMPACT_HDR_LEN + csz] = region[:csz]
    code[c1_off:c1_off + ksz] = region[csz:csz + ksz]
    if gsz:
        code[mod1_off:mod1_off + gsz] = region[csz + ksz:]
    return bytes(ctl), bytes(code)

def ue3_compact_shaders(d, label):
    """Compact Unreal Engine 3 shader records with no stored NVN control section: {u32 region_len, u32 meta_len (< 0x880), u32 0}, region (ins0 || c1 || ins1), meta.
    Reconstructs each record through ue3_compact_build and skips lookalike non-shader data that lacks a valid graphics SPH or fails GLSLC's 256-byte code-end alignment."""
    out, end, n = [], 0, len(d)
    view = memoryview(d)
    for m in UE3_COMPACT_RE.finditer(d):
        p = m.start() - 6
        if p < end: continue
        cl, ml = struct.unpack_from('<II', d, p)
        mo = p + 12 + cl
        if not (0x50 <= cl <= 0x100000 and 0x20 <= ml < UE3_COMPACT_CTL_LEN) or mo + ml > n: continue
        built = ue3_compact_build(view[p + 12:mo], view[mo:mo + ml])
        if built is None: continue
        ctl, code = built
        st = sph_stage(code)
        if not st or check(label, st, ctl, code): continue
        mod1_off, = struct.unpack_from('<I', ctl, 0x754)
        if mod1_off:
            if st != 'vs' or sph_stage(code[mod1_off - UE3_COMPACT_HDR_LEN:mod1_off + 4]) != 'vs': continue
        out.append((f'{label}#UE3@{p:x}', st, ctl, code))
        end = mo + ml
    return out

def ue3_dnbc_shaders(d, label):
    """UE3 727/78 stores one or more NVN programs in a size-prefixed LZ4 block.

    The block starts with the DNBC literal. Each decoded v1 record holds code, control and reflection.
    The end of reflection is the next record's start or the end of the block.
    """
    out = []
    end = 0
    for match in re.finditer(b'[\x40-\xef]DNBC', d):
        at = match.start()
        if at < max(8, end): continue
        raw, stored = struct.unpack_from('<II', d, at - 8)
        if not (0 < stored <= raw <= 0x100000 and at + stored <= len(d)): continue
        try: body = lz4_block(d[at:at + stored], raw)
        except ValueError: continue
        if not body.startswith(b'DNBC\x01\0\0\0'): continue
        pos = 0
        while pos < len(body):
            where = f'{label}#UE3@{at:x}+{pos:x}'
            if body[pos:pos + 8] != b'DNBC\x01\0\0\0': red(f'{where}: expected a DNBC v1 header')
            nk, code_off, nc, ctl_off, nr, ref_off = field(body, '<6I', pos + 8, where)
            if code_off != 0 or ctl_off != nk or ref_off != ctl_off + nc:
                red(f'{where}: inconsistent DNBC shader ranges')
            start = pos + 32
            code = span(body, start + code_off, nk, where)
            ctl = span(body, start + ctl_off, nc, where)
            span(body, start + ref_off, nr, where)
            stage = glslc_stage(ctl, code)
            why = check(where, stage, ctl, code) if stage else 'unknown NVN stage'
            if why: red(f'{where}: {why}')
            out.append((where, stage, ctl, code))
            pos = start + ref_off + nr
        end = at + stored
    return out


def ue3_shaders(d, label):
    """Shader records of an Unreal Engine 3 game's shader caches (Batman: Arkham Knight: GlobalShaderCache-Switch.bin, 'BMSG', 1,847 shaders; CombinedShaderCache-Switch.xxx, a package holding
    22,874 once its chunks are decoded, ue3_body; none of 68 other packages sampled holds any): u32 record length, u32 code area length, u32 control length (0x880), on the global cache one more u32,
    then the code area, right followed by its control section. Found by the control section's magic, its code area length (+0x704) back to the code area's magic, and the two lengths in front.
    Mortal Kombat 11 stores control-first records: {u32 control size, u32 code size, u32 0, u32 control size}, then the control (with trailing compiler text/reflection) and the code area.
    Compact UE3 caches (Batman: Arkham Asylum) store no control section at all, only {u32 region_len, u32 meta_len (< 0x880), u32 0, region, meta}, reconstructed via ue3_compact_shaders when the body holds no CTL_MAGIC.
    The engine combines vertex and pixel shaders per draw, so they are paired as single-stage programs (separable_pairs)"""
    if d.startswith((UE3_DNBC_CACHE, UE3_LZ4_PACKAGE)):
        return ue3_dnbc_shaders(d, label)
    out = []
    for m in re.finditer(re.escape(CTL_MAGIC), d):
        c = m.start()
        if c + 0x708 > len(d): continue
        # MK11 stores {u32 control size, u32 code size, u32 0, u32 control size},
        # then the control (including compiler text) and finally the code area.
        if c >= 16:
            nc, nk, zero, repeat = struct.unpack_from('<IIII', d, c - 16)
            own, ncode = struct.unpack_from('<I', d, c + 0x20)[0], struct.unpack_from('<I', d, c + 0x704)[0]
            a = c + nc
            if not zero and nc == repeat and 0x760 <= own <= nc and nk == ncode and nk > 0 and a + nk <= len(d):
                ctl, code = d[c:a], d[a:a + nk]
                st = glslc_stage(ctl, code)
                why = check(label, st, ctl, code) if st else 'no stage in the code area header'
                if why: red(f'{label}: shader record at {c:#x} ({st}): {why}')
                out.append((f'{label}#UE3@{c:x}', st, ctl, code))
                continue
        n = struct.unpack_from('<I', d, c + 0x704)[0]; a = c - n
        if a < 12 or d[a:a + 4] not in (GFX_MAGIC, CS_MAGIC): continue
        nctl = next((lc for k in (4, 8) if a - k - 4 >= 0 for ln, lc in [struct.unpack_from('<II', d, a - k - 4)] if ln == n and 0x760 <= lc <= 0x1000), None)
        if nctl is None or c + nctl > len(d): continue
        ctl, code = d[c:c + nctl], d[a:c]
        st = 'cs' if code[:4] == CS_MAGIC else sph_stage(code)
        why = check(label, st, ctl, code) if st else 'no stage in the code area header'
        if why: red(f'{label}: shader record at {c:#x} ({st}): {why}')
        out.append((f'{label}#UE3@{c:x}', st, ctl, code))
    if CTL_MAGIC not in d:
        out.extend(ue3_compact_shaders(d, label))
    return out


def ue3_shared_buffers(d, label):
    """UE3's UniShaderBuffer export (XCOM 2, main+0xcdf770): after the UObject fields and one word come three byte arrays, each length-prefixed, holding control, code and reflection."""
    export, = field(d, '<I', 8, label)
    if export < 12 or b'\x10\0\0\0UniShaderBuffer\0' not in d[:export]: red(f'{label}: no UniShaderBuffer export')
    at, arrays = export + 0x30, []
    data = memoryview(d)
    for name in ('control', 'code', 'reflection'):
        size, = field(data, '<I', at, f'{label}: {name} array size')
        at += 4
        arrays.append(span(data, at, size, f'{label}: {name} array'))
        at += size
    if at != len(d): red(f'{label}: UniShaderBuffer arrays do not fill the export')
    return arrays[0], arrays[1]


def ue3_shared_shaders(d, label, controls, codes):
    """UNIS v1 cache records refer to the shared NVN buffers by offset (main+0xcca610). The reflection bytes and their offset are local to the record."""
    out, seen = [], set()
    for m in re.finditer(b'UNIS\x01\0\0\0', d):
        off = m.start()
        if off < 4 or off + 0x20 > len(d): continue
        size, _, _, nk, k, nc, c, nr, r = struct.unpack_from('<9I', d, off - 4)
        if size != 0x20 + r + nr or off + size > len(d) or k & 0xff or c & 7 or nk < 0x34 or nc < 0x760: continue
        ref = (k, nk, c, nc)
        if ref in seen: continue
        seen.add(ref)
        where = f'{label}#UE3@{off:x}'
        ctl, code = bytes(span(controls, c, nc, where)), bytes(span(codes, k, nk, where))
        st = glslc_stage(ctl, code)
        why = check(where, st, ctl, code) if st else 'no shader stage in the referenced sections'
        if why: red(f'{where}: {why}')
        out.append((where, st, ctl, code))
    return out


def ue3_shared_cache(d, path, rel):
    controls, codes = ue3_shared_buffers(d, '/' + rel)
    platform = os.path.basename(path).removeprefix('UniShaderBuffer-').removesuffix('.upk')
    out = []
    for name in (f'GlobalShaderCache-{platform}.bin', f'RefShaderCache-{platform}.upk'):
        cache = os.path.join(os.path.dirname(path), name)
        if not os.path.isfile(cache): continue
        label = '/' + os.path.join(os.path.dirname(rel), name).replace(os.sep, '/')
        with open(cache, 'rb') as f: data = f.read()
        body = ue3_body(data, label) if ue3_package(data, os.path.splitext(name)[1]) else data
        out.extend(ue3_shared_shaders(body, label, controls, codes))
    if not out: red(f'/{rel}: no UNIS references in the sibling shader caches')
    return out


UE_LEGACY, UE_IO = 'UE legacy pak', 'UE IoStore'
def ue_legacy_jobs(files, parts=64, mains=()):
    """Unreal paks whose shaders are inline in the cooked packages (uepak.inline_shaders): legacy paks (version 4, DRAGON QUEST XI S: pakchunk0-Switch.pak and pakchunk1-Switch.pak, 13.8 GB,
    and the update's *_0_P.pak) and version 11 paks without shader code archives (OCTOPATH TRAVELER II: Majesty-Switch.pak, 3.3 GB). The engine mounts them all as one view, and a patch pak
    (name ending in _P.pak) wins over the others for the same path. Only the newest copy of each path is scanned. With IoStore on (Mario & Luigi: Brothership) the cooked packages are the export bundles
    of the containers beside such a pak, the pak holding only the global shader cache of the shaders: those chunks are scanned too, the newest copy of each chunk ID (uepak.mount_order).
    A v8 or v9 pak can supply a global shader cache and shared shader archives together. Only the inline files go to this scan, and either can lead to inline IoStore bundles with an empty index.
    A pak whose index is encrypted (Little Nightmares II: Helios-Switch.pak, version 8, every entry encrypted too) is opened with the AES key from mains, the ExeFS main of every version
    (uepak.Keys), and its jobs carry the key: (UE_LEGACY, names, key). An encrypted container (DRAGON BALL Sparking! ZERO: every pakchunk*-Switch.utoc, the index of the pak beside each
    encrypted too) is read with the key that opens that pak, else the first key found, and its jobs carry it: (UE_IO, chunks, key).
    → ([(pak path, rel, (UE_LEGACY, names[, key])) or (TOC path, rel, (UE_IO, chunk indices[, key])), …] in about equal raw sizes, the pak and container paths taken)"""
    key_of = uepak.Keys(mains)
    def key(p):
        try: return key_of(p)
        except (OSError, ValueError, struct.error): return None
    paks = []
    for p, r in files:
        if not p.endswith('.pak'): continue
        try: inline, archives = uepak.pak_shader_sources(p, key(p))
        except (OSError, ValueError, struct.error): continue
        if inline: paks.append((p, r, archives))
    if not paks: return [], set()
    view, keys = {}, {}
    for p, r, archives in sorted(paks, key=lambda x: (x[1].endswith('_P.pak'), x[1])):   # patch paks last, so they replace; one view per pak folder (one per version given)
        try:   # all of a pak's names or none: a patch pak read halfway would still replace the base pak's files
            keys[p] = key_of(p); pk = uepak.Pak(p, keys[p])
            # Unreal config files hold no GPU code. Some paks encrypt those entries even when the index and shaders are in the clear.
            entries = [(name, pk.entry(name)) for name in pk.files
                       if not name.lower().endswith('.ini') and not (archives and name.endswith('.ushaderbytecode'))]
            folder = os.path.dirname(p)
            for name, entry in entries:
                identity = (folder, posixpath.normpath(pk.mount + name))   # pak names use / on every host
                if entry.get('deleted'): view.pop(identity, None)
                else: view[identity] = (p, r, name, entry['raw'])   # shared archives routed through uepak.job
        except (OSError, ValueError) as e: print(f'[RED] /{r}: the pak cannot be read ({e}); its shaders are left out', flush=True)
    chunks, taken, folders = {}, {p for p, _, _ in paks}, {os.path.dirname(p) for p, _, _ in paks}
    for p, r in sorted(((p, r) for p, r in files if p.endswith('.utoc') and os.path.dirname(p) in folders), key=lambda x: uepak.mount_order(x[0])):
        try: t = uepak.Toc(p)
        except (OSError, ValueError, struct.error) as e: print(f'[RED] /{r}: the container cannot be read ({e}); its shaders are left out', flush=True); continue
        bundles = t.export_bundles()
        if not bundles: continue
        if t.encrypted:
            beside = p[:-len('.utoc')] + '.pak'
            keys[p] = (key(beside) if os.path.exists(beside) else None) or next(iter(key_of.found), None)
            if not keys[p]: print(f'[RED] /{r}: the container is encrypted and no key of the game opens the pak beside it; its shaders are left out', flush=True); continue
        taken.update([p, *t.ucas_paths()])
        chunks.update({(os.path.dirname(p), t.ids[i]): (p, r, i, t.ranges[i][1]) for i in bundles})
    jobs = []
    def job(p, r, tag, ns): return (p, r, (tag, tuple(ns), keys[p]) if keys.get(p) else (tag, tuple(ns)))
    for tag, items in ((UE_LEGACY, view.values()), (UE_IO, chunks.values())):
        cur, size, step = collections.defaultdict(list), 0, sum(v[3] for v in items) / parts
        for p, r, name, raw in sorted(items, key=lambda x: (x[1], x[2])):
            cur[(p, r)].append(name); size += raw
            if size >= step: jobs += [job(p_, r_, tag, ns) for (p_, r_), ns in cur.items()]; cur, size = collections.defaultdict(list), 0
        jobs += [job(p_, r_, tag, ns) for (p_, r_), ns in cur.items()]
    return jobs, taken

_PAKS = {}
def ue_packages(items, out, shown=8):
    """Cooked packages [(label, read() → bytes)] of one job, each scanned on its own: one that does not read costs that package, not the rest of its job (a job is about 1/64 of a pak's bytes, up to
    thousands of files), and only the first few of a job get a line, as a host that is gone fails every package after it, each with its output.
    → extra for scan_file's result: ('unreadable', the first reason, how many), or None"""
    first, lost = '', 0
    for label, read in items:
        try: ue_inline_shaders(read(), label, out)
        except (Exception, SystemExit) as e:   # red() is a SystemExit
            why = unreadable_why(e, label); first = first or why; lost += 1
            if lost <= shown: print(f'[RED] {why} (its shaders are left out)', flush=True)
    return ('unreadable', first, lost) if lost else None

def ue_legacy_shaders(path, rel, names, out, key=None):
    """Files of an Unreal pak with inline shaders (ue_legacy_jobs), each decoded block by block (Zlib and LZ4 in uepak.py; others with the game's own decoder, DRAGON QUEST XI S: LZ5) and scanned
    for the shader records the engine keeps inline; key: the AES key of a pak whose index and entries are encrypted (ue_legacy_jobs) → ue_packages's extra"""
    pk = _PAKS.get(path) or _PAKS.setdefault(path, uepak.Pak(path, key))
    label = lambda name: re.sub(r"^(\.\./)+", "", posixpath.normpath(pk.mount + name))   # / on every host so ../ strips and labels match profile shader_groups
    return ue_packages(((f'/{rel}#{label(name)}', lambda name=name: pk.read(name, decode=oodle)) for name in names), out)

def ue_io_shaders(path, rel, chunks, out, key=None):
    """Export bundles of an IoStore container (ue_legacy_jobs), decoded with the game's own decoder as far as its blocks need it, and scanned as a pak's cooked packages are; labelled by the package's
    path where the container has a directory index, so that shader_groups and the shader map read as for a pak; key: an encrypted container's AES key (ue_legacy_jobs) → ue_packages's extra"""
    t, names = _PAKS.get(path) or _PAKS.setdefault(path, (lambda k: (k, k.names()))(uepak.Toc(path, key)))
    return ue_packages(((f'/{rel}#{names.get(i) or t.ids[i].hex()}', lambda i=i: t.read(i, decode=oodle)) for i in chunks), out)

ZLIB_HEAD = re.compile(b'\x78[\x01\x5e\x9c\xda]')
def ue_inline_shaders(d, label, out):
    """Shaders kept inline in cooked Unreal packages (UE 4.18, DRAGON QUEST XI S: each material's shader map in its .uexp, 38 to 87 shaders in the ones looked at, and the engine's global shaders in
    Engine/GlobalShaderCache-GLSL_SWITCH.bin, 945): each shader's code is a byte array (i32 length, then the bytes) holding one zlib stream, which inflates to an LSLG record as in the shader code
    archives (uepak.lslg). Found by the zlib header and the length in front of it: a stream that inflates whole from exactly that many bytes and starts with LSLG (every such stream in the files
    looked at). A record stored without compression (LSLG right after its length) is taken too.
    Unreal Engine 4.27 (OCTOPATH TRAVELER II: no shader code archives, each material's shaders in its .uexp, the global ones in Engine/GlobalShaderCache-SF_GLSL_SWITCH.bin) keeps them as the
    entries of FShaderMapResourceCode: the code (i32 length, then an LZ4 block, the engine's shader compression since 4.26), the raw size (i32) and the frequency (u8). Found by the LZ4 block's
    first literals, which are the record's LSLG: the token (and its literal length bytes) right in front, the length before them, and a block that decodes to exactly the raw size after it.
    Unreal paks can also contain standalone GLSLC outputs (ACE COMBAT 7's trueSKY plugin).
    The engine combines vertex and pixel shaders per draw (separable_pairs)"""
    import zlib
    if d.startswith(GLSLC_MAGIC) and glslc_layout(d, 0)[0] == len(d):
        out.extend(glslc_shaders(d, label, need=False, offsets=(0,)))
    def take(s, at, *, probe=False):
        if s.startswith(b'LSLG') and s[4:6] in UE_RT_TAG:
            modules = uepak.lslg_rt_records(s)
            if modules is None:
                if probe: return False
                red(f'{label}: the shader record at {at:#x} has invalid LSLG ray module ranges')
            items = []
            for j, (ctl, code) in enumerate(modules):
                where = f'{label}#UE{at:x}#RT{j}'
                why = check(where, 'rt', ctl, code) if code else 'empty code area'
                if why:
                    if probe: return False
                    red(f'{where}: {why}')
                items.append((where, 'rt', bytes(ctl), bytes(code)))
            out.extend(items)
            return True
        rec = uepak.lslg(s)
        if rec:
            tag, ctl, code = rec; st = UE_TAG.get(tag)
            if not st:
                if probe: return False
                red(f'{label}: the shader record at {at:#x} has stage tag {tag}')
        else:
            sage = uepak.sage_record(s) if s.startswith(b'LSLG') else None
            if not sage:
                if probe: return False
                red(f'{label}: the shader record at {at:#x} is not an LSLG record of the known layout')
            _, ctl, code = sage; st = nvn2_stage(ctl, code)
            tag = s[4:6].decode('latin1')
            if not st or UE_TAG.get(tag) != st:
                if probe: return False
                red(f'{label}: the shader record at {at:#x} has stage tag {tag} (control says {st})')
        why = check(label, st, ctl, code) if code else 'empty code area'
        if why:
            if probe: return False
            red(f'{label}: shader at {at:#x} ({st}): {why}')
        out.append((f'{label}#UE{at:x}', st, bytes(ctl), bytes(code)))
        return True
    view = memoryview(d)
    for m in ZLIB_HEAD.finditer(d):
        i = m.start(); n = int.from_bytes(d[i - 4:i], 'little') if i >= 4 else 0
        if not 2 <= n <= len(d) - i: continue
        # Other package data can look like a zlib header with a length in front of it.
        # Probe in small chunks so each false match does not copy or inflate that whole span.
        end = i + n
        probe, head = zlib.decompressobj(), b''
        try:
            for pos in range(i, end, 256):
                head += probe.decompress(view[pos:min(pos + 256, end)], 4 - len(head))
                if len(head) == 4 or probe.eof: break
            if head != b'LSLG': continue
            z = zlib.decompressobj()
            s = z.decompress(view[i:end])
        except zlib.error: continue
        if z.eof and not z.unused_data: take(s, i)
    for m in re.finditer(b'LSLG', d):
        i = m.start(); n = int.from_bytes(d[i - 4:i], 'little') if i >= 4 else 0
        # A literal LSLG can be part of a compressed stream. Require a valid shader before taking it as stored data.
        if 2 <= n <= len(d) - i and take(d[i:i + n], i, probe=True): continue
        for j in range(i - 1, max(i - 6, 4) - 1, -1):   # an LZ4 block whose first literals start here: token at j, then (literal length 15 and up) its length bytes
            t, ext = d[j] >> 4, d[j + 1:i]
            if (t < 15 and ext) or (t == 15 and not (ext and ext[-1] < 0xff and all(x == 0xff for x in ext[:-1]))): continue
            n = int.from_bytes(d[j - 4:j], 'little')
            if not 8 <= n <= len(d) - j - 5: continue
            raw = int.from_bytes(d[j + n:j + n + 4], 'little')
            try: s = lz4_block(d[j:j + n], raw)
            except ValueError: continue
            if s[:4] == b'LSLG': take(s, j); break
    # The same tables of the shader map with the code in Oodle: Unreal Engine 5.4 for the Switch 2 (Yoshi and the Mysterious Book) with an NVN2 record that has no LSLG (uepak.sage_record), and
    # Unreal Engine 5.1 for the Switch (DRAGON BALL Sparking! ZERO: SP_GLSL_SWITCH, its global shader cache's 2,125 entries all LSLG records, taken as above).
    # A table is proved by its first entry, as the streams above are by their decode: a stream the decoder refuses, or a stored one that is no record, makes it no table. A stream that decodes to exactly
    # its raw size is one, so a record of another layout stays red below, as does any later entry that fails
    first = {}
    def proved(row):
        at, n, raw, _ = row
        s = d[at:at + n] if n == raw else oodle_supposed(bytes(d[at:at + n]), raw)
        if s is None or (n == raw and not (uepak.lslg(s) or uepak.sage_record(s))): return False
        first[at] = s
        return True
    for at, n, raw, f in uepak.shader_map_entries(d, proved):
        s = first.pop(at, None)
        if s is None: s = d[at:at + n] if n == raw else oodle(bytes(d[at:at + n]), raw)
        if s[:4] == b'LSLG':
            if n != raw: take(s, at)   # one stored as it is, its length in front, the scan for LSLG above took already
            continue
        rec = uepak.sage_record(s)
        if not rec: red(f'{label}: the shader record at {at:#x} (frequency {f}) is not a record of the known layout')
        _, ctl, code = rec; st = nvn2_stage(ctl, code)
        why = check(label, st, ctl, code) if st else 'no stage'
        if why: red(f'{label}: shader at {at:#x} ({st}): {why}')
        out.append((f'{label}#UE{at:x}', st, bytes(ctl), bytes(code)))
    # UE4 also stores Oodle records in {u64 raw size, u32 stored size, code} frames (Borderlands 3).
    # Its framing only nominates a candidate. Require room for an LSLG record before calling
    # the decoder: ordinary asset data in Dispatch resembles a frame that claims 217 raw bytes.
    if _OODLE is not None or (os.environ.get('DM_OODLE_HOST') and os.environ.get('DM_OODLE_MODULES')):
        for m in uepak.OODLE_BLOCK.finditer(d):
            at = m.start()
            if at < 12: continue
            raw, n = struct.unpack_from('<QI', d, at - 12)
            if raw < uepak.LSLG_MIN_SIZE or not 8 <= n < raw <= 1 << 26 or n > len(d) - at: continue
            s = oodle_supposed(d[at:at + n], raw)
            if s: take(s, at, probe=True)

def arh_entries(d):
    """Monolith ARH1/ARH2 index → (path, ARD offset, stored size). The ARH1 XOR trie
    reconstructs full paths; the metadata table supplies the actual file bounds.
    Format: https://github.com/roccodev/ard-tools/blob/master/docs/arh1.md
    Xenoblade 3 2.2.1: 76,445 entries in bf3.arh, 9.05 GB in bf3.ard."""
    if d[:4] == b'arh2':
        # ARH2 (Xenoblade X DE) replaces paths with hashes. Entries are
        # (u64 hash, u32 disk size, u32 expanded size); offsets accumulate
        # aligned disk sizes, which already include any XBC1 wrapper.
        # Layout: Nenkai/XbxDeTool, ArchiveHeaderFile.cs; checked against sts.arh.
        if len(d) < 16: red('ARH2: truncated header')
        count, align = struct.unpack_from('<2I', d, 4)
        if not align or align & (align - 1): red('ARH2: invalid file alignment')
        if count > (len(d) - 16) // 16: red('ARH2: index table out of bounds')
        out, off = [], 0
        for i in range(count):
            key, size, _ = struct.unpack_from('<Q2I', d, 16 + i * 16)
            if size: out.append((f'/#{key:016x}', off, size))
            off += (size + align - 1) & -align
        return out
    if len(d) < 48 or d[:4] != b'arh1': return []
    _, count, so, sn, no, nn, fo, fn, key = struct.unpack_from('<9I', d, 4)
    if nn != count * 8 or any(o > len(d) or n > len(d) - o for o, n in ((so, sn), (no, nn), (fo, fn * 24))): red('ARH1: index table out of bounds')
    key = (key ^ 0xf3f35353).to_bytes(4, 'little')
    # The format encrypts whole u32 words; a final partial word stays plain.
    dec = lambda o, n: bytes(v ^ key[i & 3] for i, v in enumerate(d[o:o + (n & ~3)])) + d[o + (n & ~3):o + n]
    strings = dec(so, sn); nodes = list(struct.iter_unpack('<ii', dec(no, nn)))
    names = {}
    for i, (nxt, prev) in enumerate(nodes):
        if nxt >= 0 or prev < 0: continue
        off = -nxt
        if off >= len(strings) or (end := strings.find(b'\0', off)) < 0 or end + 5 > len(strings) or not strings[off:end].isascii(): red('ARH1: invalid path suffix')
        fid = struct.unpack_from('<I', strings, end + 1)[0]; prefix = []; cur = i; seen = set()
        while cur:
            if cur in seen or not 0 <= cur < len(nodes): red('ARH1: invalid path trie')
            seen.add(cur); parent = nodes[cur][1]
            if not 0 <= parent < len(nodes): red('ARH1: invalid path parent')
            ch = cur ^ nodes[parent][0]
            if not 0 <= ch < 128: red('ARH1: invalid path character')
            prefix.append(ch); cur = parent
        names[fid] = (bytes(reversed(prefix)) + strings[off:end]).decode('ascii')
    out = []
    for i in range(fn):
        off, size, raw, flags, fid = struct.unpack_from('<Q4I', d, fo + i * 24)
        # HasXbc1Header (bit 1): stored size excludes the 48-byte wrapper.
        if size: out.append((names.get(fid, f'#{fid}'), off, size + (48 if flags & 2 else 0)))
    return out


def arh_jobs(files, parts=64):
    jobs, used = [], set()
    for path, rel in files:
        if not path.endswith('.arh'): continue
        with open(path, 'rb') as f: d = f.read()
        if d[:4] not in (b'arh1', b'arh2'): continue
        ard = path[:-4] + '.ard'
        if not os.path.isfile(ard): red(f'{rel}: ARH index has no ARD data file')
        entries = arh_entries(d); length = os.path.getsize(ard)
        if any(o > length or n > length - o for _, o, n in entries): red(f'{rel}: ARD entry out of bounds')
        step = max(1, (len(entries) + parts - 1) // parts)
        jobs += [(ard, rel[:-4] + '.ard', (b'ARH', entries[i:i + step])) for i in range(0, len(entries), step)]
        used.update((path, ard))
    return jobs, used


def xbc_data(d, off):
    """An XBC1 stream: 48-byte header, stored / zlib / zstd payload. Return
    (decoded bytes, end), or None for bytes that merely resemble a header."""
    if off + 48 > len(d) or d[off:off + 4] != b'xbc1': return None
    kind, raw, size = struct.unpack_from('<3I', d, off + 4)
    if kind not in (0, 1, 3) or not size or off + 48 + size > len(d): return None
    data = d[off + 48:off + 48 + size]
    if kind == 1: data = zlib.decompress(data)
    elif kind == 3: data = zstd_mod().decompress(data)
    if len(data) != raw: red(f'XBC1 @{off:#x}: expected {raw} bytes, decoded {len(data)}')
    return data, off + 48 + size


def monolith_cmp_data(d, off):
    """Firehawk effect archives: cmp\\0zlib, stored/raw sizes, zlib payload.
    These independently compressed shader resources sit inside XBC1 entries."""
    if off + 16 > len(d) or d[off:off + 8] != b'cmp\0zlib': return None
    size, raw = struct.unpack_from('<2I', d, off + 8)
    if not size or size > len(d) - off - 16: return None
    z = zlib.decompressobj()
    try: data = z.decompress(d[off + 16:off + 16 + size]) + z.flush()
    except zlib.error as e: red(f'cmp zlib @{off:#x}: damaged payload ({e})')
    if not z.eof or z.unused_data or len(data) != raw: red(f'cmp zlib @{off:#x}: payload does not match stored/raw sizes')
    return data, off + 16 + size


def hcps_shaders(d, base, label):
    """HCPS shader programs (Monolith's wishp, also embedded in models/map
    streams). SLCT gives the control/code ranges and variant descriptors; each
    NVSD's final stage record gives their sizes. Pair stages within each variant.
    Layout cross-checked against xc3_lib/src/spch.rs and the game's own bytes."""
    def span(off, n):
        if off < base or off > len(d) or n > len(d) - off: red(f'{label} HCPS @{base:#x}: section out of bounds')
        return d[off:off + n]
    span(base, 72)
    table, count = struct.unpack_from('<2I', d, base + 8)
    slct_off, slct_size, code_off, code_size, ctl_off, ctl_size = struct.unpack_from('<6I', d, base + 24)
    span(base + table, count * 8)
    slcts, codes, ctls = (span(base + o, n) for o, n in ((slct_off, slct_size), (code_off, code_size), (ctl_off, ctl_size)))
    if not code_size and not ctl_size: return []   # source-only GLSL programs (DLC model streams), no NVN binaries to extract
    out = []
    for i in range(count):
        s = struct.unpack_from('<I', d, base + table + 8 * i)[0]
        if s + 72 > len(slcts) or slcts[s:s + 4] != b'SLCT': red(f'{label} HCPS: invalid SLCT {i}')
        num, ptr = struct.unpack_from('<2I', slcts, s + 16)
        c, cn, k, kn = struct.unpack_from('<4I', slcts, s + 40)
        ce, ke = c + cn, k + kn
        if s + ptr + num * 8 > len(slcts) or ce > len(ctls) or ke > len(codes): red(f'{label} HCPS SLCT {i}: variant range out of bounds')
        for j in range(num):
            po, pn = struct.unpack_from('<2I', slcts, s + ptr + j * 8); p = s + po
            if pn < 32 or p + pn > len(slcts): red(f'{label} HCPS: invalid NVSD')
            vo, vn = struct.unpack_from('<2I', slcts, p + 24)
            if not vn or vo + vn * 20 > pn: red(f'{label} HCPS: invalid NVSD stage records')
            _, vs, ps, vc, pc = struct.unpack_from('<5I', slcts, p + vo + (vn - 1) * 20)
            pend, kend = c + vc + pc, k + vs + ps
            if pend > ce or kend > ke: red(f'{label} HCPS: program exceeds SLCT range')
            # A vertex bundle can include a geometry stage (shd_lgt.wishp:
            # 768-byte vertex + 256-byte geometry, two 0x880 controls). NVSD's
            # vertex size covers both; each NVN control gives its own code size.
            while c < pend:
                # One asset can contain both Maxwell and NVN2 HCPS programs
                # (Xenoblade X DE). Read each control's own version and lengths.
                if c + NVN2_KEY_CTL > pend: red(f'{label} HCPS: truncated control')
                nvn2 = nvn2_ctl(ctls[c:c + NVN2_KEY_CTL])
                if not nvn2 and c + 0x708 > pend: red(f'{label} HCPS: truncated control')
                nc = struct.unpack_from('<I', ctls, c + (0x30 if nvn2 else 0x20))[0]
                nk = struct.unpack_from('<I', ctls, c + (0x44 if nvn2 else 0x704))[0]
                if nc < (NVN2_KEY_CTL if nvn2 else 0x760) or c + nc > pend or not nk or k + nk > kend: red(f'{label} HCPS: shader exceeds program range')
                ctl, code = ctls[c:c + nc], codes[k:k + nk]; c += (nc + 7) & ~7; k += nk
                st = nvn2_stage(ctl, code) if nvn2 else glslc_stage(ctl, code)
                why = check(label, st, ctl, code) if st else 'unknown stage'
                if why: red(f'{label} HCPS SLCT {i} variant {j}: {why}')
                out.append((f'{label}#HCPS@{base:#x}#var{i}.{j}', st, ctl, code))
            if k != kend: red(f'{label} HCPS: unused program code bytes')
        if c != ce or k != ke: red(f'{label} HCPS SLCT {i}: unused control/code bytes')
    return out


def slct_shaders(d, base, label):
    """A standalone SLCT has its control/code offsets relative to itself.
    Monolith embeds this form in main, without an HCPS header. Present those
    same relative sections to the HCPS reader; no code or control bytes change.
    Its text-bearing control sections are individually aligned to eight bytes."""
    if base + 72 > len(d): return []
    c, cn, k, kn = struct.unpack_from('<4I', d, base + 40)
    size = max(c + cn, k + kn)
    if min(c, k) < 72 or size > len(d) - base: return []
    header = bytearray(80); header[:4] = b'HCPS'
    struct.pack_into('<2I', header, 8, 72, 1)
    struct.pack_into('<6I', header, 24, 80, size, 80, size, 80, size)
    return hcps_shaders(bytes(header) + d[base:base + size], 0, f'{label}#SLCT@{base:#x}')


def monolith_shaders(d, label, out):
    """Scan decoded archive entries and their XBC1 streams without relying on
    extensions: model streams and map data embed HCPS alongside other assets."""
    # An NDSR pack (the upscaler's networks): Xenoblade Chronicles 2's Switch 2 Edition keeps /monolib/shader/ndsr.pck as an XBC1 member of bf2.ard, whose decoded
    # payload comes back here; without this its 9 shaders the title screen draws with were left out (Xenoblade DE's Switch 2 Edition ships the same pack loose)
    if d[:4] == b'NDSR': out.extend(ndsr_shaders(d, label)); return
    pos = 0; compressed = []
    # Separate literal scans use Python's fast substring search. Alternation's
    # character-set search is costly across the archive's decoded texture data.
    markers = sorted((m.start(), magic == b'xbc1', len(magic)) for magic in (b'xbc1', b'cmp\0zlib') for m in re.finditer(magic, d))
    for off, xbc, size in markers:
        if off < pos: continue
        result = xbc_data(d, off) if xbc else monolith_cmp_data(d, off)
        pos = off + size if result is None else result[1]
        if result is not None:
            compressed.append((off, pos))
            monolith_shaders(result[0], f'{label}#{"XBC1" if xbc else "cmp-zlib"}@{off:#x}', out)
    ci = 0
    for m in re.finditer(b'HCPS', d):
        base = m.start()
        while ci < len(compressed) and compressed[ci][1] <= base: ci += 1
        if ci < len(compressed) and compressed[ci][0] <= base: continue   # a zstd literal is not a decoded container
        if base + 8 <= len(d) and struct.unpack_from('<I', d, base + 4)[0] in (1000, 1010): out.extend(hcps_shaders(d, base, label))
    # Effect asset packs keep complete GLSLC outputs alongside HCPS programs.
    # As above, compressed literals are visited only after decoding their stream.
    out.extend(glslc_shaders(d, label, need=False, skip=compressed))


def arh_shaders(path, rel, entries, out):
    with open(path, 'rb') as f:
        for name, off, size in entries:
            f.seek(off); data = f.read(size)
            monolith_shaders(data, f'/{rel}{name}', out)


GZIP_FLOOR = 1 << 30   # ungzip's budget for any file: deflate reaches about 1000x on repetitive data, and a file over budget counts as unreadable, which stops a registered game's build even if it holds no shaders

def ungzip(d, label):
    """Validate every gzip member and bound decoded bytes before looking for shader containers."""
    import gzip, io
    limit = max(GZIP_FLOOR, NEST * len(d))
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(d)) as stream: out = stream.read(limit + 1)
    except (OSError, EOFError, zlib.error) as e: red(f'{label}: invalid gzip stream ({e})')
    if len(out) > limit: red(f'{label}: gzip stream expands beyond its {limit:#x} byte budget')
    return out


YAZ0_RUNS = tuple((len(r[0]), tuple(map(len, r[1:]))) for r in (format(h, '08b').split('0') for h in range(256)))   # a group header's literal runs: before its first back-reference, and after each one
YAZ0_REF = tuple((b >> 4 and (b >> 4) + 2, ((b & 15) << 8) + 1) for b in range(256))   # a back-reference's first byte: its length (0: one more byte + 0x12) and its distance less the second byte
YAZ0_RATIO = 91   # the most one byte of a Yaz0 stream decodes to: a back-reference of 3 bytes copies at most 0x111
_YAZ0_NATIVE = os.environ.get('DM_YAZ0_NATIVE') != '0'   # False when DM_YAZ0_NATIVE=0, in fuzz_shader_split, or in workers after a failed parent build


@functools.cache
def yaz0_native():
    """dm_yaz0 of yaz0.c (beside this file) through ctypes, or None where disabled (DM_YAZ0_NATIVE=0) or where it cannot be built or loaded (native_c.load): yaz0 then decodes in Python alone, with the same output"""
    if os.environ.get('DM_YAZ0_NATIVE') == '0': return None
    import native_c
    lib = native_c.load(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'yaz0.c'))
    if lib is None: return None
    f = lib.dm_yaz0; f.restype = ctypes.c_int; f.argtypes = (ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
    return f


def yaz0(s, label='Yaz0'):
    """Yaz0 decompression (Super Mario 3D World + Bowser's Fury: almost all of RomFS is .szs = SARC wrapped in Yaz0; Breath of the Wild's base RomFS: 31,304 Yaz0 files, 15.7 GB decoded).
    Group header bits: 1 = one literal byte; 0 = back-reference, 2 bytes {length high nibble, 12-bit distance} (distance + 1); length 0 reads one more byte + 0x12, else + 2. Overlapping copies are expanded by their period.
    The C decoder (yaz0.c) runs where it builds, into n bytes only when the stream can decode to that many (YAZ0_RATIO: a damaged header allocates no more than the item-by-item loop
    could reach). The Python decoder below runs where it does not, when DM_YAZ0_NATIVE=0, and after any failure of the C one, which gives no message: the same output and the same errors either way.
    In Python, whole groups go in batches: past the first 0x1000 bytes (no distance reaches before the start), g groups that can neither read past the stream (a group reads at most 1 + 8 * 3 bytes) nor pass n
    (it writes at most 8 * 0x111), each literal run one slice (YAZ0_RUNS). The rest, the start, the end and a damaged stream, goes item by item, with the same output and errors.
    About 70 MB/s per core in Python and 1,115 MB/s in C on Breath of the Wild's files (M5 Pro, Python 3.13; 79% of their items are literals, 31% of their headers 0xff)"""
    n = int.from_bytes(s[4:8], 'big'); slen = len(s)
    if _YAZ0_NATIVE and n and n <= YAZ0_RATIO * (slen - 16) and (dec := yaz0_native()):
        out = bytearray(n); src = s if isinstance(s, bytes) else bytes(s)
        if not dec(src, slen, ctypes.byref(ctypes.c_char.from_buffer(out)), n): return bytes(out)
    out = bytearray(); si = 16
    try:
        while len(out) < n:
            o = len(out)
            if o >= 0x1000 and (g := min((slen - si) // 25, (n - o) // 0x888)) > 0:
                for _ in range(g):
                    k, rest = YAZ0_RUNS[s[si]]; si += 1
                    if k: out += s[si:si + k]; si += k; o += k
                    for k in rest:
                        ln, dist = YAZ0_REF[s[si]]; dist += s[si + 1]
                        if ln: si += 2
                        else: ln = s[si + 2] + 0x12; si += 3
                        st = o - dist; o += ln
                        out += out[st:st + ln] if dist >= ln else (out[st:] * (ln // dist + 1))[:ln]
                        if k: out += s[si:si + k]; si += k; o += k
                continue
            h = s[si]; si += 1
            for _ in range(8):
                if h & 0x80:
                    out.append(s[si]); si += 1
                else:
                    b1, b2 = s[si], s[si + 1]; si += 2
                    dist, ln = ((b1 & 15) << 8 | b2) + 1, b1 >> 4
                    if ln: ln += 2
                    else: ln = s[si] + 0x12; si += 1
                    st = len(out) - dist
                    if st < 0: red(f'{label}: a back-reference at {si:#x} reaches {-st:#x} bytes before the start')
                    out += out[st:st + ln] if dist >= ln else (out[st:] * (ln // dist + 1))[:ln]
                if len(out) >= n: break
                h <<= 1
    except IndexError: red(f'{label}: the Yaz0 stream ends at {len(s):#x} with {len(out):#x} of its {n:#x} bytes decoded')
    return bytes(out[:n])

def sarc_members(d, label='SARC'):
    """(name, bytes) of each member of a SARC: the header, SFAT (its entries), SFNT (the names), then the data, where every member lies. A member range outside the data
    (one spanning the whole archive would be scanned as the archive again, without end) is a damaged archive"""
    bom = d[6:8]
    if bom == b'\xff\xfe': order = '<'
    elif bom == b'\xfe\xff': order = '>'
    else: red(f'{label}: invalid SARC byte-order mark {bom.hex()}')
    hl, _, _, doff = field(d, order + 'HHII', 4, f'{label} SARC header')
    n = field(d, order + 'H', hl + 6, f'{label} SFAT header')[0]
    names = hl + 12 + 16 * n + 8
    if not names <= doff <= len(d): red(f'{label}: SARC data at {doff:#x}, its {n} entries and the names end at {names:#x}, the archive at {len(d):#x}')
    entry = struct.Struct(order + 'IIII')
    for i in range(n):
        _, attr, s, e = entry.unpack_from(d, hl + 12 + entry.size * i)
        if s == e and s <= len(d) - doff + 0x100: continue   # empty trailing member whose aligned start sits just past unpadded EOF (Pikmin 3 Deluxe: 0-byte exist.bin in 135 .szs archives)
        if not s <= e <= len(d) - doff: red(f'{label}: SARC member {i} at {s:#x}..{e:#x} of the data lies outside its {len(d) - doff:#x} bytes')
        if attr >> 24:   # up to the name's own NUL: splitting the rest of the archive per member was quadratic (Fire Emblem Fortune's Weave's Layout/Common.arc.zst: 6 minutes)
            o = names + (attr & 0xffffff) * 4; z = d.find(b'\0', o)
            nm = d[o:z if z >= 0 else len(d)].decode('utf-8', 'replace')
        else: nm = f'#{i}'
        yield nm, d[doff + s:doff + e]

NV_STAGES = ['vs', 'ps', 'gs', 'hs', 'ds', 'cs']   # NVN stage order
UNITY_NVN2_HEADER = '<37i'
COMMON, TREES = None, {}   # Unity common strings and borrowed type trees (given when the pool starts)
ZDICTS, _ZD = {}, {}       # zstd dictionaries by ID (given when the pool starts) and their digested form in this process
TARGET_NVN2: bool | None = None   # whether the target program's SDK is Switch 2 (True = Ounce/NVN2, False = NX/NVN1, None = unknown)

def _pool_init(common, trees, zdicts, roots, yaz0_ok=True, target_nvn2: bool | None = None, spool_dir: str | None = None):
    global COMMON, TREES, ZDICTS, _YAZ0_NATIVE, TARGET_NVN2, SPOOL_DIR
    COMMON, TREES, ZDICTS, _YAZ0_NATIVE, TARGET_NVN2, SPOOL_DIR = common, trees, zdicts, yaz0_ok, target_nvn2, spool_dir
    descriptors = ExitStack()
    descriptors.enter_context(reuse_descriptors(roots))
    Finalize(None, _spool_close, exitpriority=1)
    Finalize(None, descriptors.close, exitpriority=0)   # also runs when a forked worker exits

def zs_dicts(romfs):
    """Tears of the Kingdom compresses its RomFS files with zstd dictionaries (the frame header names one, ID 1 for the shader packages). They ship as Pack/ZsDic.pack.zs:
    a SARC (itself plain zstd) of *.zsdic files, each a zstd dictionary (magic 0xEC30A437, then its ID). → {ID: dictionary}; {} without that file (Mario's .zs are plain zstd)"""
    p = os.path.join(romfs, 'Pack/ZsDic.pack.zs')
    if not os.path.exists(p): return {}
    with open(p, 'rb') as fh:
        d = zstd_mod().decompress(fh.read())
    try:
        return sarc_zs_dicts(d, '/Pack/ZsDic.pack.zs')
    except ValueError as e:
        red(str(e))

def unzs_dict(d, did, where):
    """zstd frames that name dictionary did, decompressed with it from ZDICTS"""
    zstd = zstd_mod()
    if did not in ZDICTS: red(f'{where}: a frame needs zstd dictionary {did}, which Pack/ZsDic.pack.zs does not have')
    if did not in _ZD: _ZD[did] = zstd.ZstdDict(ZDICTS[did])
    return zstd.decompress(d, zstd_dict=_ZD[did])

def unzs(path):
    """Decompress all frames in process, using the dictionary from ZDICTS if the file names one."""
    with open(path, 'rb') as f: d = f.read()
    did = zs_dict_id(d)
    if not did: return zstd_mod().decompress(d)
    return unzs_dict(d, did, path)

def nested_zstd(d, label, limit):
    """Decode one or more concatenated zstd frames within a byte budget."""
    zstd = zstd_mod(); parts = []; rem = limit; view = d
    while view:
        if view[:4] != ZSTD_MAGIC: red(f'{label}: incomplete or trailing data in a nested zstd frame')
        did = zs_dict_id(view)
        if did:
            if did not in ZDICTS: red(f'{label}: a frame needs zstd dictionary {did}, which Pack/ZsDic.pack.zs does not have')
            if did not in _ZD:
                try: _ZD[did] = zstd.ZstdDict(ZDICTS[did])
                except (zstd.ZstdError, ValueError) as e: red(f'{label}: invalid zstd dictionary {did} ({e})')
        declared = frame_size(view)
        if declared is not None and declared > rem: red(f'{label}: zstd archive members expand to more than {NEST} times the file')
        dec = zstd.ZstdDecompressor(zstd_dict=_ZD[did]) if did else zstd.ZstdDecompressor()
        try: chunk = dec.decompress(view, max_length=rem + 1)
        except zstd.ZstdError as e: red(f'{label}: invalid nested zstd frame ({e})')
        if len(chunk) > rem or not dec.eof and not dec.needs_input:
            red(f'{label}: zstd archive members expand to more than {NEST} times the file')
        if not dec.eof: red(f'{label}: incomplete or trailing data in a nested zstd frame')
        parts.append(chunk); rem -= len(chunk); view = dec.unused_data
    return parts[0] if len(parts) == 1 else b''.join(parts)

EMZ = b'#EMZ'


def emz_decode(d, label, limit):
    """Decode the raw Deflate stream in an EMZ wrapper, within the archive budget."""
    size, start = field(d, '<II', 8, f'{label} EMZ header')
    if not 16 <= start < len(d): red(f'{label}: invalid EMZ stream offset {start:#x}')
    if size > limit: red(f'{label}: EMZ expands beyond the archive byte budget')
    stream = zlib.decompressobj(-zlib.MAX_WBITS)
    try: decoded = stream.decompress(d[start:], size + 1)
    except zlib.error as e: red(f'{label}: invalid EMZ Deflate stream ({e})')
    if len(decoded) != size or not stream.eof or stream.unused_data:
        red(f'{label}: EMZ stream does not end at its declared size ({size} bytes)')
    return decoded


def frame_size(f):
    """The uncompressed size a zstd or LZ4 frame header records, None when it records none"""
    if f[:4] == LZ4_FRAME_MAGIC:   # FLG, BD, then the 8-byte content size when FLG bit 3 is set
        return int.from_bytes(f[6:14], 'little') if len(f) > 14 and f[4] & 8 else None
    fhd = f[4] if len(f) > 5 else 0
    single, n = fhd >> 5 & 1, (fhd >> 5 & 1, 2, 4, 8)[fhd >> 6]   # a single-segment frame always records it (1 byte at least), others only with a size flag
    if not n: return None
    o = 6 - single + (0, 1, 2, 4)[fhd & 3]   # after the window descriptor and the dictionary ID
    return int.from_bytes(f[o:o + n], 'little') + (256 if n == 2 else 0)

def unsized(d, where):
    """A size-prefixed frame (HAL's .cmp containers, Kirby and the Forgotten Land): a 4-byte little-endian uncompressed size, then a zstd frame (with a dictionary as for a zstd file)
    or an LZ4 frame (its ubin/ map data) → the frame decompressed. Bytes whose frame header records another size are not such a container and are returned as they are (Tears of the
    Kingdom's 1,202 Cave/…/C.crbin.<hash>/*.quad files: the word before the frame is that hash). A frame that records none must decompress to exactly the prefix's size; one that does not,
    or does not decompress, is reported and returned as it is. So is a dictionary ZDICTS does not have, rather than stopping the split as for a zstd file: the ID may be any bytes after a magic at +4"""
    n, f = struct.unpack_from('<I', d)[0], d[4:]
    if frame_size(f) not in (None, n): return d
    did = zs_dict_id(f)
    try:
        if f[:4] == LZ4_FRAME_MAGIC:
            import lz4.frame
            dec = lz4.frame.decompress(f)
        elif did and did not in ZDICTS: dec = None
        else: dec = unzs_dict(f, did, where) if did else zstd_mod().decompress(f)
    except Exception as e: why = str(e) or type(e).__name__
    else:
        if dec is None: why = f'the frame needs zstd dictionary {did}, which Pack/ZsDic.pack.zs does not have'
        elif len(dec) == n: return dec
        else: why = f'the size prefix says {n} bytes, the frame holds {len(dec)}'
    print(f'[RED] {where}: a size-prefixed frame that did not open ({why}): the file is read as it is', flush=True)   # a container that stays closed holds its shaders unread
    return d

def unity_program(code, where, stage=None, *, nvn2=False):
    """Unity's Switch program code → [(stage, control, code)]; stage = the subprogram's stage from m_ParsedForm, which only the pre-2019.3 layout needs"""
    if not nvn2 and len(code) >= 0x14 and code[0x10:0x14] == CTL_MAGIC:   # before 2019.3: 0x10 header + control section + code area, one stage
        if stage is None: red(f'{where}: pre-2019.3 subprogram whose stage is not in m_ParsedForm')
        nctl, ncode = struct.unpack_from('<2i', code, 8); a = 0x10; end = a + nctl + ncode
        ctl, cd = code[a:a + nctl], code[a + nctl:end]
        why = check(where, stage, ctl, cd) if end <= len(code) else 'block out of bounds'
        if why: red(f'{where} {stage}: {why}')
        if end != len(code): red(f'{where}: program code is {len(code):#x} bytes, but control section + code area end at {end:#x}')
        return [(stage, ctl, cd)]
    # Unity's Switch 2 records have nine slots in each array and a trailing header word. The offsets are relative to the end of that header.
    count, header = (9, UNITY_NVN2_HEADER) if nvn2 else (6, '<24i')
    h = field(code, header, 0, where)
    start = end = struct.calcsize(header)
    out = []
    for i in range(count):
        off, nctl, ncode = h[count + i], h[2 * count + i], h[3 * count + i]
        if off == -1: continue
        a = start + off
        if off < 0 or nctl < 0 or ncode < 0 or a + nctl + ncode > len(code):
            red(f'{where}: stage {i} block out of bounds')
        ctl, cd = code[a:a + nctl], code[a + nctl:a + nctl + ncode]
        if nvn2:
            st = nvn2_stage(ctl, cd) if nvn2_ctl(ctl) else None
            if st is None: red(f'{where}: stage {i} has no valid NVN2 stage header')
        else:
            st = NV_STAGES[i]
        why = check(where, st, ctl, cd)
        if why: red(f'{where} {st}: {why}')
        out.append((st, ctl, cd)); end = max(end, a + nctl + ncode)
    if end != len(code): red(f'{where}: program code is {len(code):#x} bytes, but the stage blocks end at {end:#x}')
    return out

def unity_stages(o):
    """Shader object → {subprogram index: stage}, from the passes of m_ParsedForm (progVertex / progFragment / ... m_SubPrograms[].m_BlobIndex)"""
    m = {}
    for sub in (o.get('m_ParsedForm') or {}).get('m_SubShaders', []):
        for p in sub.get('m_Passes', []):
            for program_field, st in (('progVertex', 'vs'), ('progFragment', 'ps'), ('progGeometry', 'gs'), ('progHull', 'hs'), ('progDomain', 'ds')):
                for sp in (p.get(program_field) or {}).get('m_SubPrograms', []): m.setdefault(sp.get('m_BlobIndex'), st)
    return m

def unity_code_blobs(o):
    """Shader object → the subprogram indices that hold program code, or None when every entry does (before Unity 2022). Unity 2022 also keeps the parameters of each program in the blob
    as entries of their own (m_ParameterBlobIndices of each program), and the player's programs are m_PlayerSubPrograms[tier][].m_BlobIndex (Ace Attorney Investigations Collection, Unity 2022.3).
    Both fields came together: UnityPy's type trees for 2020.3.18 (Engage) and 2021.3 have neither, so older games read every entry as before"""
    progs = [p.get(f) or {} for sub in (o.get('m_ParsedForm') or {}).get('m_SubShaders', []) for p in sub.get('m_Passes', [])
             for f in ('progVertex', 'progFragment', 'progGeometry', 'progHull', 'progDomain')]
    if not any('m_ParameterBlobIndices' in p for p in progs): return None
    return {sp['m_BlobIndex'] for p in progs for tier in p.get('m_PlayerSubPrograms', []) for sp in tier}

def unity_compute(x, base, trees):
    """ComputeShader objects (class 72) of a serialized file → [(where, 'cs', control, code)]: each kernel variant's code is a program code with one stage, compute (Monster Train 2,
    Unity 2022.3: the post-processing stack's 12 compute shaders, its colour grading LUT baker among them, in Data/sharedassets2.assets). Raises NoTree in the first pass, so the file is scanned
    again with the borrowed trees and unityfs.py's layouts; in the second pass a class still without a tree is reported and its kernels left out, as before compute shaders were read.
    Unity 2022.3 lists a kernel's variants in uniqueVariants; Unity 2020.3 keys them by keyword set in variantMap (AI: THE SOMNIUM FILES - nirvanA Initiative's bundles, whose type trees say so).
    Unity 2019.4 has no variant wrapper: each named kernel holds its code directly (Pokemon Brilliant Diamond's GPU skinning).
    A kernel may have no code at all, so nothing to translate: 11 of the 142 in DAVE THE DIVER's Data/resources.assets (Unity 6000.0.52f1; ParticleGrid's BuildContactList, ClothRendering's UpdateClothMesh)
    have an empty code, no buffers and no constants. Reading one as a program would lose every shader of the file."""
    import unityfs
    out = []
    try:
        for cid, pid, o in unityfs.serialized_objects(x, COMMON, {unityfs.CLASS_COMPUTE_SHADER}, trees):
            for v in o['variants']:
                # Unity's GraphicsDeviceType: Switch = 22, Switch2 = 29. An asset can also carry another renderer's code.
                if v['targetRenderer'] not in (22, 29): continue
                for k in v['kernels']:
                    name = k['name']
                    if isinstance(name, dict): name = name['name']   # Unity 5.5 FastPropertyName
                    variants = k['uniqueVariants'] if 'uniqueVariants' in k else [p['second'] for p in k['variantMap']] if 'variantMap' in k else [k]
                    for i, u in enumerate(variants):
                        if not u['code']: continue
                        where = f'{base}#{o["m_Name"]}#{name}.{i}'
                        code = u['code']
                        start = struct.calcsize(UNITY_NVN2_HEADER)
                        nvn2 = v['targetRenderer'] == 29 and nvn2_ctl(code[start:start + NVN2_KEY_CTL])
                        out.extend((where, st, ctl, cd) for st, ctl, cd in unity_program(code, where, 'cs', nvn2=nvn2))
    except unityfs.NoTree as e:
        if not TREES: raise
        print(f'[RED] {base}: ComputeShader objects that no bundle lends a type tree to and unityfs.py has no layout for, their kernels are left out ({e})', flush=True)
        return []
    # The NSP script may derive shader-only tables when a new reader adds compute kernels to a registered build.
    # Emit the actual reader's key/source evidence; guessing from asset names could admit unrelated table changes.
    for where, _, ctl, code in out:
        print('unity compute source: ' + json.dumps([skey(ctl, code), where]), flush=True)
    return out

def unity_pass_pairs(o, programs):
    """Legacy one-stage programs → vertex / pixel-input-cover pairs within each parsed pass and platform.
    Unity selects the stages separately; their blob indices differ even with the same keywords (Obra Dinn's OneBit/Rope: vertex 0, pixel 8).
    Cover every pixel input of the pass, including variants with stage-specific keywords and stripped-variant fallbacks, without assuming equal keyword lists
    or forming the full Cartesian product. These supplemental pairs feed output padding through pso_pairs.tsv, leaving existing evidence-pair tables unchanged."""
    pairs = set()
    for sub in (o.get('m_ParsedForm') or {}).get('m_SubShaders', []):
        for p in sub.get('m_Passes', []):
            for plat in {plat for plat, _ in programs}:
                stages = {}
                for program_field, stage in (('progVertex', 'vs'), ('progFragment', 'ps')):
                    stages[stage] = {}
                    for sp in (p.get(program_field) or {}).get('m_SubPrograms', []):
                        program = programs.get((plat, sp.get('m_BlobIndex')))
                        if program and program[0] == stage:
                            _, ctl, code = program
                            stages[stage][skey(ctl, code)] = (ctl, code)
                cover = pixel_input_cover(stages['ps'])
                pairs.update((v, f) for v in stages['vs'] for f in cover)
    return pairs

def unity_asset(d):
    import unityfs
    bundle = unityfs.bundle_payload(d)
    if bundle is not None: return bundle
    if d[8:11] == b'\0\0\0' and unityfs.is_serialized(d): return d
    return None

def unity_shaders(d, label, out, trees):
    """Shaders and compute shaders in a UnityFS bundle or serialized file → out and legacy pass pairs; raises NoTree when no type tree is available"""
    import unityfs
    if COMMON is None: red(f'{label}: a Unity asset, but main has no Unity common string table')
    pairs = set()
    sers = unityfs.bundle_files(d) if d[:8] == unityfs.UNITYFS else [('', d)]
    for node, x in sers:
        if not unityfs.is_serialized(x): continue
        for cid, pid, o in unityfs.serialized_objects(x, COMMON, {unityfs.CLASS_SHADER}, trees):
            name = o['m_ParsedForm']['m_Name'] if 'm_ParsedForm' in o else o.get('m_Name', '?')
            stages = unity_stages(o)
            legacy = {}
            for plat, k, sp in unityfs.shader_programs(o, unity_code_blobs(o)):
                where = f'{label}{":" + node if node else ""}#{name}#var{plat}.{k}'
                code = unityfs.subprogram(sp)[4]
                programs = unity_program(code, where, stages.get(k), nvn2=plat == 27)
                out.extend((where, st, ctl, cd) for st, ctl, cd in programs)
                if len(code) >= 0x14 and code[0x10:0x14] == CTL_MAGIC: legacy[plat, k] = programs[0]
            pairs |= unity_pass_pairs(o, legacy)
        out.extend(unity_compute(x, f'{label}{":" + node if node else ""}', trees))
        out.extend(unity_text_glslc(x, f'{label}{":" + node if node else ""}'))
    return pairs

def unity_text_glslc(x, base):
    """Whole GLSLC outputs that a game keeps in a TextAsset of a serialized file → [(where, stage, control, code)]. FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition (Unity 2018.4.2f1)
    draws its maps and effects with programs of its own, outside Unity's Shader objects: the TextAsset shader.switch.vfxsb in Data/resources.assets (11 MB, header word 0x20160817) holds
    1,160 GLSLC outputs of a vertex and a pixel stage each (1,207 distinct keys), which the game hands to NVN itself; without them its ground tiles and effects were not drawn.
    The bytes are only decoded when the file holds the GLSLC magic, and glslc_shaders keeps only outputs that pass its checks, so files without such TextAssets give what they gave before"""
    import unityfs
    if b'\x91\x68\x86\x19' not in x: return []
    out = []
    for pid, name, b in unityfs.text_assets(x, COMMON):
        if b'\x91\x68\x86\x19' in b: out += glslc_shaders(b, f'{base}#{name}', need=False)
    return out

NEST = 16   # archives in archives scan_blob opens (SARC, PlatinumGames' DAT): real files nest a few. A damaged or crafted one could nest one per header's length, or have every
            # member point at the same inner archive, its work doubling with each level. Two budgets start at NEST times the file: left[0], the members a file's archives open,
            # each counted by what it takes up in its archive, and left[1], what compressed members expand to (shared across the whole file). A decoded compressed member gives
            # only its own subtree a traversal budget for its remaining levels without crediting siblings or growing left[1]. Counting a Yaz0 member by what it expands to in the
            # first budget paid twice for the same bytes, once for the member and once for its members (GitHub issue #640: Mario Kart 8 Deluxe's UI/<lang>/race.sarc, 204 KB, holds
            # one layout archive that expands 9 times, which then added up to 18 times the file)
NSGZ = b'NSGZ    '
NSGZ_MAX = 16 << 20   # top-level expansion floor (matches fuzzlib.allowed); sparse BNSH controls compress 30x+, past NEST * len(d)

def nsgz_shaders(d, label, budget=None, offsets=None):
    """Fenrir's HSPK packages and main embed NSGZ records: eight magic bytes, a u64 compressed length, then one gzip stream holding a BNSH.
    Inside an HSPK container every magic is a record and malformed headers fail loudly; in other blobs (such as main) a magic whose length does not fit or whose payload does
    not open with a gzip header is a literal string and is skipped, while matching gzip records are validated strictly. When nested inside an archive, budget is scan_blob's
    shared expansion budget left[1]; at top level, allow up to max(NSGZ_MAX, 256 * len(d)) decoded bytes."""
    strict = d[:4] == b'HSPK'
    out, pos, skip = [], 0, 0
    limit = max(NSGZ_MAX, 256 * len(d)) if budget is None else budget[0]
    it = iter(offsets) if offsets is not None else None
    while (pos := next(it, -1) if it is not None else d.find(NSGZ, pos)) >= 0:
        if pos < skip: continue
        where = f'{label}#NSGZ@{pos:#x}'
        if pos + 16 > len(d):
            if strict: field(d, '<Q', pos + 8, where)
            break
        size = struct.unpack_from('<Q', d, pos + 8)[0]
        start, end = pos + 16, pos + 16 + size
        if end > len(d):
            if strict: red(f'{where}: compressed data runs past the package')
            pos += len(NSGZ); continue
        if not strict and (size < 20 or d[start:start + 3] != b'\x1f\x8b\x08'):
            pos += len(NSGZ); continue
        stream = zlib.decompressobj(31)
        try: member = stream.decompress(d[start:end], limit + 1)
        except zlib.error as e: red(f'{where}: invalid gzip stream ({e})')
        limit -= len(member)
        if budget is not None: budget[0] = limit
        if limit < 0: red(f'{where}: decoded shaders exceed the expansion budget')
        if not stream.eof or stream.unused_data: red(f'{where}: gzip stream does not match its record length')
        if member[:8] != b'BNSH\0\0\0\0': red(f'{where}: decoded record is not BNSH')
        if field(member, '<I', 0x1c, where)[0] != len(member): red(f'{where}: BNSH length does not match the decoded record')
        out.extend(bnsh_shaders(member, 0, where))
        skip = pos = end
    return out

VFS2 = b'VFS2'
VFS2_MAX = 16 << 20   # single GLSLC output upper bound; keeps corrupt/fuzz length prefixes within fuzzlib's allocation cap
_VFS2_INV = bytes(range(255, -1, -1))

def vfs_pack(data, mode, label):
    """VFS3 PACK assets use a length prefix and a zstd 0.4 frame, predating the standard format."""
    if mode == 0: return bytes(data)
    if mode != 3 or data[4:8] != b'\x24\xb5\x2f\xfd':
        red(f'{label}: unsupported VFS pack encoding {mode}')
    size, = field(data, '<I', 0, label)
    if not 0 < size <= 128 << 20: red(f'{label}: invalid VFS pack length {size}')
    import ctypes
    import ctypes.util
    try:
        lib = ctypes.CDLL(ctypes.util.find_library('zstd') or 'libzstd.dylib')
        decode = lib.ZSTDv04_decompress
    except (OSError, AttributeError):
        red(f'{label}: requires libzstd with legacy v0.4 support (brew install zstd)')
    decode.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t)
    decode.restype = ctypes.c_size_t
    out = bytearray(size)
    if decode(ctypes.byref(ctypes.c_char.from_buffer(out)), size, bytes(data[4:]), len(data) - 4) != size:
        red(f'{label}: failed to decode {size} bytes of zstd v0.4')
    return out


def vfs2_shaders(d, label):
    """Cornfox & Bros. VFS2 archive (Oceanhorn: Monster of Uncharted Seas data.vfs): 'VFS2', u32 ndir, ndir × 20-byte directory records ({hash, idx, parent, first_sub, first_file}),
    u32 nfile, nfile × 24-byte file records ({hash, idx, flags, dir_idx, offset, stored_size}), u32 names_off (0 = omitted), then payload data from data_start (data_start + offset).
    Optional tail at names_off: u32 nfile + length-prefixed UTF-8 file names, u32 ndir + directory names. Per-file mode (flags & 7): 0 raw, 1 bitwise-NOT (^ 0xff),
    2 u32 inflated length + zlib stream. Every indexed entry's bounds and encoding are validated; entries whose payload opens with GLSLC_MAGIC are decoded and read by glslc_shaders."""
    # Early VFS3 adds a payload alignment before the VFS2 directory table.
    v3 = d[:4] == b'VFS3'
    start = 8 if v3 else 4
    if len(d) < start + 12 or (not v3 and d[:4] != VFS2): red(f'{label}: truncated VFS2 header ({len(d)} bytes)')
    with memoryview(d) as mv:
        align = field(mv, '<I', 4, label)[0] if v3 else 1
        if align not in (1, 16, 32): red(f'{label}: invalid VFS alignment {align}')
        ndir, = field(mv, '<I', start, f'{label} VFS2 header')
        if ndir > (len(mv) - start - 12) // 20: red(f'{label}: VFS2 directory table ({ndir} entries) lies outside the {len(mv):#x} bytes there are')
        file_count_at = start + 4 + ndir * 20
        nfile, = field(mv, '<I', file_count_at, f'{label} VFS2 file count')
        file_off = file_count_at + 4
        if nfile > (len(mv) - file_off - 4) // 24: red(f'{label}: VFS2 file table ({nfile} entries) lies outside the {len(mv):#x} bytes there are')
        # Both VFS3 layouts use 16-byte alignment. Identify 40-byte records by the
        # 64-bit pointer after them and the matching count at the name table.
        wide_at = file_off + nfile * 40
        wide = False
        if v3 and wide_at + 8 <= len(mv):
            ptr, = struct.unpack_from('<Q', mv, wide_at)
            wide = wide_at + 8 <= ptr <= len(mv) - 4 and struct.unpack_from('<I', mv, ptr)[0] == nfile
        names_off_at = wide_at if wide else file_off + nfile * 24
        names_off, = field(mv, '<Q' if wide else '<I', names_off_at, f'{label} VFS name table offset')
        data_start = (names_off_at + (8 if wide else 4) + align - 1) & -align
        data_end = names_off if names_off else len(mv)
        if names_off and not data_start <= names_off <= len(mv):
            red(f'{label}: VFS2 name table offset {names_off:#x} lies outside [{data_start:#x}, {len(mv):#x}]')
        parents = [struct.unpack_from('<i', mv, start + 4 + i * 20 + 8)[0] for i in range(ndir)]
        for i, p in enumerate(parents):
            if p < -1 or p >= ndir: red(f'{label}: VFS2 directory {i} has out-of-range parent {p}')
        fnames, dnames = None, None
        if names_off:
            tpos = names_off
            nf, = field(mv, '<I', tpos, f'{label} VFS2 file name count'); tpos += 4
            if nf != nfile: red(f'{label}: VFS2 file name count {nf} does not match file count {nfile}')
            fnames = []
            for i in range(nf):
                ln, = field(mv, '<I', tpos, f'{label} VFS2 file name #{i} length'); tpos += 4
                if ln > len(mv) - tpos: red(f'{label}: VFS2 file name #{i} ({ln:#x} bytes at {tpos:#x}) lies outside the {len(mv):#x} bytes there are')
                fnames.append(bytes(mv[tpos:tpos + ln]).decode('utf-8', 'replace')); tpos += ln
            nd, = field(mv, '<I', tpos, f'{label} VFS2 directory name count'); tpos += 4
            if nd != ndir: red(f'{label}: VFS2 directory name count {nd} does not match directory count {ndir}')
            dnames = []
            for i in range(nd):
                ln, = field(mv, '<I', tpos, f'{label} VFS2 directory name #{i} length'); tpos += 4
                if ln > len(mv) - tpos: red(f'{label}: VFS2 directory name #{i} ({ln:#x} bytes at {tpos:#x}) lies outside the {len(mv):#x} bytes there are')
                dnames.append(bytes(mv[tpos:tpos + ln]).decode('utf-8', 'replace')); tpos += ln
        dir_cache = {}
        def dir_path(idx, names):
            if idx in dir_cache: return dir_cache[idx]
            parts, cur, seen = [], idx, set()
            while cur >= 0:
                if cur in seen: red(f'{label}: VFS2 directory parent cycle at {cur}')
                seen.add(cur)
                if names[cur]: parts.append(names[cur])
                cur = parents[cur]
            res = '/'.join(reversed(parts))
            dir_cache[idx] = res
            return res
        found = []
        data_span = data_end - data_start
        for i, record in enumerate(struct.iter_unpack('<QQQ4I' if wide else '<6I', mv[file_off:names_off_at])):
            if wide: off, sz, raw, _, _, flg, dir_idx = record
            else: _, _, flg, dir_idx, off, sz = record
            if ndir and dir_idx >= ndir: red(f'{label}: VFS2 entry #{i} names directory {dir_idx} of {ndir}')
            if fnames is not None and dnames is not None:
                dn = dir_path(dir_idx, dnames) if ndir else ''
                where = f'{dn}/{fnames[i]}' if dn else fnames[i]
            else:
                where = f'#{i}'
            if off > data_span or sz > data_span - off:
                red(f'{label}: VFS2 entry {where} ({sz:#x} bytes at {off:#x}) lies outside the {data_span:#x}-byte data section')
            at, mode = data_start + off, flg & 7
            if wide:
                if not where.lower().endswith(('.vs', '.ps', '.gs', '.cs', '.cache')): continue
                if not 0 < raw <= 128 << 20: red(f'{label}/{where}: invalid VFS3 decoded length {raw}')
                if mode == 0 and sz == raw:
                    body = bytes(mv[at:at + sz])
                elif mode == 3:
                    with mv[at:at + sz] as frame:
                        try: body = zstd_block(frame, raw)
                        except zstd_mod().ZstdError as e: red(f'{label}/{where}: invalid VFS3 zstd frame ({e})')
                else: red(f'{label}/{where}: invalid VFS3 encoding {mode} or stored length {sz}')
                found.extend(glslc_shaders(body, f'{label}/{where}'))
                continue
            if v3:
                if not where.endswith('.pac'): continue
                body = vfs_pack(mv[at:at + sz], mode, f'{label}/{where}')
                found.extend(glslc_shaders(body, f'{label}/{where}', need=False))
                continue
            if mode == 0:
                if sz < 0x48 or mv[at:at + 4] != GLSLC_MAGIC: continue
                body = bytes(mv[at:at + sz])
            elif mode == 1:
                if sz < 0x48 or bytes(mv[at:at + 4]).translate(_VFS2_INV) != GLSLC_MAGIC: continue
                body = bytes(mv[at:at + sz]).translate(_VFS2_INV)
            elif mode == 2:
                if sz < 6: red(f'{label}: VFS2 compressed entry {where} is shorter than its 4-byte length and zlib header ({sz} bytes)')
                ulen, = struct.unpack_from('<I', mv, at)
                try: head = zlib.decompressobj().decompress(mv[at + 4:at + min(sz, 4 + 4096)], 4)
                except zlib.error as e: red(f'{label}: VFS2 entry {where} has an invalid zlib stream: {e}')
                if head != GLSLC_MAGIC: continue
                if not 0x760 < ulen <= VFS2_MAX:
                    red(f'{label}: VFS2 shader entry {where} declares {ulen:#x} inflated bytes (outside (0x760, {VFS2_MAX:#x}])')
                z = zlib.decompressobj()
                try: body = z.decompress(mv[at + 4:at + sz], ulen + 1)
                except zlib.error as e: red(f'{label}: VFS2 shader entry {where} failed to inflate: {e}')
                if not z.eof or z.unused_data or len(body) != ulen:
                    red(f'{label}: VFS2 shader entry {where} inflated to {len(body)} bytes (expected {ulen}, eof={z.eof}, trailing={len(z.unused_data)})')
            else:
                red(f'{label}: VFS2 entry {where} uses unsupported encoding mode {mode} (flags {flg:#x})')
            found.extend(glslc_shaders(body, f'{label}/{where}', need=True))
    return found


PAK2 = b'PAK2\x01\0\x01\0'
PAK2_ENTRY = struct.Struct('<Q4IQ')
PAK2_SHADER_MAX = 16 << 20

def inflate_exact(d, start, size, decoded, label):
    stream = zlib.decompressobj()
    try: body = stream.decompress(d[start:start + size], decoded + 1)
    except zlib.error as e: red(f'{label}: invalid zlib stream ({e})')
    if len(body) != decoded or not stream.eof or stream.unused_data:
        red(f'{label}: zlib stream does not match its stored and decoded lengths')
    return body

def gdat_shaders(d, label):
    """GxArchivedFile: little-endian offset/size pairs. Shader packages (spk) and
    individual vertex/pixel binaries (vsb/psb) wrap NVN records in a big-endian
    ZLIB envelope. The same archive also stores whole GLSLC outputs."""
    count = struct.unpack_from('<I', d, 4)[0]
    end = 8 + count * 8
    if end > len(d): red(f'{label}: truncated GDAT index')
    found = []
    for i in range(count):
        off, size = struct.unpack_from('<II', d, 8 + 8 * i)
        where = f'{label}#GDAT@{off:#x}'
        if off < end or off + size > len(d): red(f'{where}: invalid GDAT entry range')
        end = off + size
        if size < 4: continue
        magic = d[off:off + 4]
        if magic == GLSLC_MAGIC:
            found.extend(glslc_shaders(d[off:end], where))
        elif magic in (b'\0kps', b'\0bsv', b'\0bsp'):
            if size < 144 or d[off + 128:off + 132] != b'BILZ': red(f'{where}: missing shader compression header')
            decoded, stored = struct.unpack_from('>II', d, off + 132)
            if stored > size - 144 or decoded > 128 << 20: red(f'{where}: invalid shader package size')
            body = inflate_exact(d, off + 144, stored, decoded, where)
            found.extend(contiguous_shaders(body, where, 'RAW'))
    return found

def pak2_resource_head(d, offset, size, compressed, label):
    end = offset + size
    if not compressed: return d[offset:min(end, offset + 0x24)]
    stream, head = zlib.decompressobj(), b''
    try:
        for pos in range(offset, end, 256):
            head += stream.decompress(d[pos:min(pos + 256, end)], 0x24 - len(head))
            if len(head) == 0x24 or stream.eof: break
    except zlib.error as e: red(f'{label}: invalid zlib entry ({e})')
    return head

def pak2_shaders(d, label):
    """Super Evil Megacorp PAK2 v1.1: a tail index has 32-byte rows with a hash, offset, stored/aligned/decoded sizes and a compression tag (high byte).
    Shader entries are RSC0 resources: stored and decoded payload sizes at +4/+8, zlib flag at +0xc, payload at +0x20. Each decoded shader is one whole GLSLC output.
    Splintered Fate's overhead.pak2 compresses both the entry and its RSC0 payload. Read only the resource header for unrelated assets."""
    if len(d) < 0x28: red(f'{label}: truncated PAK2 header')
    major, minor, count, index = struct.unpack_from('<HHQQ', d, 4)
    if (major, minor) != (1, 1): red(f'{label}: unsupported PAK2 version {major}.{minor}')
    if not 0x28 <= index <= len(d) or len(d) - index != count * PAK2_ENTRY.size:
        red(f'{label}: PAK2 index does not fit the archive')
    found, previous_end = [], 0x28
    for row in range(count):
        _, off, stored, padded, decoded, mode = PAK2_ENTRY.unpack_from(d, index + row * PAK2_ENTRY.size)
        where = f'{label}#RSC0@{off:#x}'
        if off < previous_end or padded != ((stored + 15) & ~15) or off + padded > index:
            red(f'{where}: invalid PAK2 entry range')
        previous_end = off + padded
        if mode not in (0, 1 << 56) or (not mode and stored != decoded):
            red(f'{where}: invalid PAK2 entry encoding {mode:#x}')
        head = pak2_resource_head(d, off, stored, bool(mode), where)
        if head[:4] != b'RSC0': continue
        stored_body, decoded_body, flags = field(head, '<III', 4, where)
        compressed_body = bool(flags & 1)
        if not compressed_body and head[0x20:] != GLSLC_MAGIC: continue
        if decoded != 0x20 + stored_body or (not compressed_body and stored_body != decoded_body):
            red(f'{where}: RSC0 payload does not fit its entry')
        if max(stored, decoded, decoded_body) > PAK2_SHADER_MAX:
            red(f'{where}: shader resource exceeds {PAK2_SHADER_MAX:#x} bytes')
        resource = inflate_exact(d, off, stored, decoded, where) if mode else d[off:off + stored]
        body = inflate_exact(resource, 0x20, stored_body, decoded_body, where) if compressed_body else resource[0x20:]
        if body[:4] != GLSLC_MAGIC: continue
        if len(body) < 0x48 or glslc_layout(body, 0)[0] != len(body):
            red(f'{where}: GLSLC output does not fill the RSC0 payload')
        found.extend(glslc_shaders(body, where, offsets=(0,)))
    return found

def scan_blob(d, label, out, depth=0, left=None, hits=None):
    if depth > NEST: red(f'{label}: archives nested more than {NEST} deep')
    if d[:4] == HBH1: out.append(hbh1_shader(d, label)); return
    if d[:8] == NNDXDHSC: out.append(nndxdhsc_shader(d, label)); return
    if d[:4] == VFS2: out.extend(vfs2_shaders(d, label)); return
    if d[:4] == CPCK: out.extend(cpck_shaders(d, label)); return
    if d[:8] in ADJACENT_NVN_HEADERS:
        out.extend(phyre_shaders(d, label)); return
    if d[:4] == b'SHN!': out.extend(shn_shaders(d, label)); return
    if d[:12] == ANVIL_CODE: out.extend(anvil_shaders(d, label)); return   # Anvil's ShaderDataNVN.bin: shader records from its first byte
    if d[:4] == ANVIL_SBIN and len(d) >= 12 and d[4:8] == b'\x71\0\0\0': out.extend(anvil_nvn2_shaders(d, label, expected=struct.unpack_from('<I', d, 8)[0])); return   # Anvil Switch 2 ShaderData.bin ('SBIN' v0x71)
    if bytes(d[:4]) in NXSH_STAGES: out.append(nxsh_shader(d, 0, label, strict=True)); return
    if d[:8] == CIVBSF: out.extend(civbsf_shaders(d, label)); return
    if d[:8] == SUMO_MUX:
        members = list(sumo_members(d, label))
        if left is None: n = NEST * sum(len(member) for _, member in members); left = ([n], [n])   # as with Yaz0, count decoded bytes, not compressed bytes
        for nm, member in members: scan_blob(member, label + nm, out, depth + 1, left)
        return
    if d[:4] in (b'HCPS', b'xbc1', b'DRSM', b'DMPA', b'DMXM') or d[:8] == b'cmp\0zlib':
        monolith_shaders(d, label, out)
        return
    if bytes(d[:8]) in PACX4_ROOTS or pacx402_outer(d):   # LZ4 chunks: as with Yaz0, the budget counts decoded bytes
        parts = pacx4_parts(d, label)
        if left is None: n = NEST * max(len(d), sum(len(p) for _, p in parts)); left = ([n], [n])
        for nm, p in parts: scan_blob(p, f'{label}/{nm}', out, depth + 1, left)
        return
    for at in ((m.start() for m in re.finditer(SLCT_MAGIC, d)) if hits is None else hits.offsets[SLCT_MAGIC]): out.extend(slct_shaders(d, at, label))
    stored = len(d)   # what the member takes up in its archive
    compressed = d[:4] in (b'Yaz0', ZSTD_MAGIC, EMZ)
    if d[:4] == b'Yaz0':
        if left is not None:   # charged by its header before it is decoded
            left[1][0] -= int.from_bytes(d[4:8], 'big')
            if left[1][0] < 0: red(f'{label}: the Yaz0 archive members expand to more than {NEST} times the file')
        d = yaz0(d, label)
    elif d[:4] == ZSTD_MAGIC:
        d = nested_zstd(d, label, left[1][0] if left is not None else max(16 << 20, 256 * stored))
        if left is not None: left[1][0] -= len(d)
    elif d[:4] == EMZ:
        d = emz_decode(d, label, left[1][0] if left is not None else max(16 << 20, 256 * stored))
        if left is not None: left[1][0] -= len(d)
    if left is None: n = NEST * len(d); left = ([n], [n])   # the file itself: traversal bytes and compressed-member expansion
    else:
        left[0][0] -= stored
        if left[0][0] < 0: red(f'{label}: the archive members add up to more than {NEST} times the file (members that overlap)')
        # Children of a decoded archive traverse its decoded storage on their own
        # remaining-level budget; siblings do not receive this credit, and all
        # decompression across the file still spends the shared left[1] budget.
        if compressed: left = ([(NEST - depth) * len(d)], left[1])
    if d[:4] == b'SARC':
        for nm, m in sarc_members(d, label): scan_blob(m, f'{label}/{nm}', out, depth + 1, left)
        return
    if d[:4] == b'NARC' and b'\xfe\xff'.startswith(d[4:6]):   # Camelot's Nitro NARC containers (cra.py, little-endian BOM 0xFFFE; skips unrelated NARC headers such as Ikaruga's .arc archives): each member packed by its first byte, so its size says nothing about the budget above
        import cra
        try: members = cra.narc_members(d, label)
        except cra.Error as e: red(str(e))   # preserve the reader's layout diagnosis through the split's rejection contract
        for i, m in enumerate(members):
            where = f'{label}/{i}'
            try: unpacked = cra.undo(m)
            except cra.Error as e: red(f'{where}: {e}')
            scan_blob(unpacked, where, out, depth + 1)
        return
    if d[:4] == b'BAHS': out.extend(bahs_shaders(d, label)); return
    if d[:4] == RGXD: out.extend(rgxd_shaders(d, label)); return
    if d[:4] == b'NDSR': out.extend(ndsr_shaders(d, label)); return
    if d[:4] == b'NDVE': out.extend(ndve_shaders(d, label)); return
    if d[:4] == b'ROUL': out.extend(roul_shaders(d, label)); return
    if roulibr_table(d): out.extend(roulibr_networks(d, 0, label, 'ROULIBR')); return
    if shaders := sead_prim_shaders(d, label): out.extend(shaders); return
    if d[:len(TFXO)] == TFXO: out.extend(tfxo_shaders(d, label)); return
    if d[:4] == SHARC: out.extend(sharc_shaders(d, label)); return
    if d[:8] == SHAD: out.extend(shad_shaders(d, label)); return
    if d[:4] == b'MSHD': out.extend(mshd_shaders(d, label)); return
    if d[:8] == DBX: out.extend(dbx_shaders(d, label)); return
    if d[:4] == PGDAT and len(d) >= 0x1c and (mem := pgdat_members(d, label)) is not None:   # PlatinumGames
        for nm, m in mem: scan_blob(m, f'{label}/{nm}', out, depth + 1, left)
        return
    if d[:4] in PG_STAGES and len(d) >= 0x18 and d[(o := struct.unpack_from('<I', d, 0xc)[0]):o + 4] == CTL_MAGIC: out.extend(pg_shader(d, label)); return
    if shaders := pg_sized_shader(d, label): out.extend(shaders); return
    if (shaders := viper_shader(d, label)) is not None: out.extend(shaders); return   # Star Fox's shader binaries
    if shaders := octane_shader(d, label): out.extend(shaders); return   # Avalanche Octane's shader binaries
    if shaders := nvn_loose(d, label): out.extend(shaders); return
    if d[:4] == b'RYHP':
        if shaders := phyre_cluster_shaders(d, label): out.extend(shaders); return
    if d[:4] == b'RYHP' or d[8:12] == GFX_MAGIC or length_prefixed_code(d):
        if shaders := phyre_shaders(d, label): out.extend(shaders); return
        if d[:4] == b'RYHP' and GLSLC_MAGIC in d:
            if shaders := glslc_shaders(d, label, need=False): out.extend(shaders); return
    if d[:4] == b'VIPR':   # Star Fox's resource containers: two of them wrap the engine's NDSR upscaler networks (ounce-nvn2-upper_left_ndsr.bin), 40 shaders each, as a file inside
        for m in re.finditer(b'NDSR', d):
            if m.start() + 0x20 <= len(d) and d[m.start() + 4:m.start() + 6] == b'\x00\x01': out.extend(ndsr_shaders(d[m.start():], f'{label}#NDSR@{m.start():#x}'))
        return
    if hits is None:
        if NSGZ in d: out.extend(nsgz_shaders(d, label, left[1] if depth else None))
    elif hits.offsets[NSGZ]:
        out.extend(nsgz_shaders(d, label, left[1] if depth else None, offsets=hits.offsets[NSGZ]))
    for at in ((m.start() for m in re.finditer(b'BNSH\0\0\0\0', d)) if hits is None else hits.offsets[b'BNSH\0\0\0\0']):
        if at + 0x20 > len(d): continue   # too near the end for a BNSH header
        size = struct.unpack_from('<I', d, at + 0x1c)[0]
        if at + size <= len(d) and d[at + 0x60:at + 0x64] == b'grsc': out.extend(bnsh_shaders(d, at, label))
    if hits is None:
        if MGFX in d: out.extend(mgfx_shaders(d, label))
        if NEEDLE in d: out.extend(needle_shaders(d, label))
        if SUMO_NX in d or NVNSH in d: out.extend(sumo_shaders(d, label))
        if CTL_MAGIC in d and NXSH_RE.search(d): out.extend(nxsh_embedded(d, label))
    else:
        if hits.offsets[MGFX] or (hits.has_mgfx and label.lower().endswith(XNB_EXTENSIONS)):
            out.extend(mgfx_shaders(d, label, offsets=hits.offsets[MGFX]))
        if hits.offsets[NEEDLE]: out.extend(needle_shaders(d, label, offsets=hits.offsets[NEEDLE]))
        if hits.offsets[SUMO_NX] or hits.offsets[NVNSH]: out.extend(sumo_shaders(d, label, sumo_offsets=hits.offsets[SUMO_NX], nvnsh_offsets=hits.offsets[NVNSH]))
        if hits.has_ctl and hits.nxsh: out.extend(nxsh_embedded(d, label, offsets=hits.nxsh))

MODS_SOURCE = '/mods/'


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

SMASH_ARC = struct.pack('<Q', 0xABCDEF9876543210)   # smash_arc.MAGIC (scan_file reads only the first bytes, without importing the reader)
BND2 = b'bnd2'
BND2_LAYOUTS = {2: (3, 0x40), 3: (4, 0x50)}   # version → (blocks per resource, entry size): 2 in Burnout Paradise Remastered, 3 in Need for Speed: Hot Pursuit Remastered

def bnd2_resources(d, label):
    """The resources of a Criterion Bundle 2 ('bnd2'; version 2 in Burnout Paradise Remastered, 3 in Need for Speed: Hot Pursuit Remastered): → [(resource ID, type, block, data)].
    The version sets the number of blocks a resource has, B (BND2_LAYOUTS: 3 or 4), and every offset after the first array follows from it.
    Header: +0x04 version, +0x08 platform, +0x10 entry count, +0x14 entry table offset, +0x18 B block data offsets (u32), then the flags (bit 0: resources zlib-compressed).
    An entry (0x40 bytes in v2, 0x50 in v3): +0x00 resource ID u64, +0x08 import hash u64, +0x10 B uncompressed sizes, then B sizes on disk (each with the alignment in the top
    nibble), then B offsets (from that block's data offset), then import offset, type ID, import count u16, flags u8, stream index u8.
    Block 0 is main memory, block 1 graphics memory. Hot Pursuit Remastered's SHADERS.BNDL keeps one whole GLSLC output in block 1 of each type 0x8 resource (2,112)"""
    ver, _, _, cnt, eoff = field(d, '<5I', 4, f'{label}: bnd2 header')
    blocks, entry = BND2_LAYOUTS.get(ver, (0, 0))
    table_end = eoff + cnt * entry
    if not blocks or eoff < 0x30 or table_end > len(d): red(f'{label}: bnd2 version {ver} with {cnt} entries at {eoff:#x} is not a layout this reader knows')
    *datoff, flags = field(d, f'<{blocks + 1}I', 0x18, f'{label}: bnd2 header')
    out = []
    for i in range(cnt):
        e = eoff + i * entry
        rid, = struct.unpack_from('<Q', d, e); typ, = struct.unpack_from('<I', d, e + 0x14 + 12 * blocks)
        unpacked, sizes, offs = (struct.unpack_from(f'<{blocks}I', d, e + 0x10 + 4 * blocks * a) for a in range(3))
        for k in range(blocks):
            n = sizes[k] & 0x0FFFFFFF; expected = unpacked[k] & 0x0FFFFFFF
            where = f'{label}: bnd2 resource {rid:016x} block {k}'
            if not n:
                if expected: red(f'{where}: declares {expected} bytes and has none stored')
                continue
            start = datoff[k] + offs[k]
            if start < table_end: red(f'{where}: its data at {start:#x} starts inside the resource table')
            raw = span(d, start, n, where)
            if flags & 1:
                dec = zlib.decompressobj()
                try: raw = dec.decompress(raw, expected + 1)
                except zlib.error as e: red(f'{where}: damaged zlib stream ({e})')
                if not dec.eof or len(raw) != expected: red(f'{where}: incomplete zlib stream or decompressed size differs from declared size {expected}')
            elif len(raw) != expected: red(f'{where}: stored size differs from declared size {expected}')
            out.append((rid, typ, k, raw))
    return out

def bnd2_shaders(d, label):
    """GLSLC outputs in the resources of a Criterion Bundle 2 (bnd2_resources), each resource block scanned with glslc_shaders. Bundles without shaders (tracks, vehicles, UI) cost one
    inflate of each resource; the outputs' magic decides, not the resource type, whose numbering is per game"""
    found = []
    for rid, typ, k, r in bnd2_resources(d, label):
        if b'\x91\x68\x86\x19' in r: found += glslc_shaders(r, f'{label}/{rid:016x}.{typ:x}.{k}', need=False)
    return found

SHARC = b'RAHS'

def sharc_shaders(d, label):
    """GIANTS Engine SHARC v11 (Farming Simulator 26's shared/shader_switch.sharc).
    A 0x2c-byte header gives the sizes of three entry tables (24, 32 and 20 bytes per entry). The data follows the tables:
    metadata blocks, then the shader members with their property records, side records and length-prefixed names.
    Each shader member starts with five LZMA1 property bytes and decodes to one GLSLC output. The game omits LZMA end markers,
    so the GLSLC header's output length and the section checks establish whether the shader is complete."""
    if len(d) < 0x2c: red(f'{label}: truncated SHARC header')
    version, _, _, header_size, metadata_count, shader_count, hierarchy_count = struct.unpack_from('<7I', d, 4)
    if version != 11 or header_size < 0x2c:
        red(f'{label}: SHARC version {version}, header size {header_size:#x}: layout this reader does not know')
    shader_table = header_size + 24 * metadata_count
    pos = shader_table + 32 * shader_count + 20 * hierarchy_count
    if pos > len(d): red(f'{label}: SHARC entry tables end at {pos:#x}, past the file size {len(d):#x}')

    for i in range(metadata_count):
        size, properties = struct.unpack_from('<IH', d, header_size + 24 * i)
        pos += size + 5 * properties
        if pos > len(d): red(f'{label}: SHARC metadata {i} runs past the file')

    found = []
    output_limit = 10_000_000
    for i in range(shader_count):
        size, properties, side_records, _, _, _, _, names = struct.unpack_from('<8I', d, shader_table + 32 * i)
        where = f'{label}#{i}'
        chunk = span(d, pos, size, f'{where}: SHARC compressed member')
        if len(chunk) <= 5: red(f'{where}: short SHARC LZMA member')
        pos += size + 5 * properties + 16 * side_records
        if pos > len(d): red(f'{where}: SHARC property or side records run past the file')
        for _ in range(names):
            _, length = field(d, '<BB', pos, f'{where}: SHARC name header')
            pos += 2 + length
            if pos > len(d): red(f'{where}: SHARC name runs past the file')

        props = chunk[0]
        dict_size = int.from_bytes(chunk[1:5], 'little')
        try:
            dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW, filters=[{
                'id': lzma.FILTER_LZMA1,
                'dict_size': min(dict_size, output_limit),   # a member cannot refer back further than the bytes it has decoded
                'lc': props % 9, 'lp': props // 9 % 5, 'pb': props // 45,
            }])
            raw = dec.decompress(chunk[5:], max_length=output_limit + 1)
        except (lzma.LZMAError, ValueError) as e:
            red(f'{where}: damaged SHARC LZMA stream ({e})')
        if len(raw) > output_limit: red(f'{where}: SHARC member exceeds the {output_limit:,}-byte decode limit')
        expected, _, _, _ = glslc_layout(raw, 0)
        if raw[:4] != GLSLC_MAGIC or not 0 < expected <= len(raw):
            red(f'{where}: incomplete SHARC GLSLC output ({len(raw)} bytes decoded, {expected} declared)')
        found.extend(glslc_shaders(raw[:expected], where, offsets=(0,)))
    return found

HEAPS_CACHE = 'shaders.cache.nx'

def heaps_pak_files(f):
    """The files of a Heaps PAK archive, open at +0 → [(path, offset in the archive, size)], or None when it is not one (other engines' .pak files share the magic's first bytes).
    'PAK', a version byte, i32 header size (it counts these bytes, and the file data starts there), i32 data size; version 1 then holds a 64-character hash. The root entry follows, then 'DATA'.
    An entry: u8 name length, name, u8 flags; a folder (bit 0) has i32 child count and its children, a file has its position in the data (f64 with bit 1, else i32), i32 size, i32 checksum"""
    head = f.read(12)
    if len(head) < 12 or head[:3] != b'PAK' or head[3] > 1: return None
    size, dsize = struct.unpack_from('<ii', head, 4)
    if not 12 < size <= 1 << 28 or dsize < 0: return None
    h = f.read(size - 12); out = []
    def entry(p, path):
        n = h[p]; name = h[p + 1:p + 1 + n].decode('utf-8'); fl = h[p + 1 + n]; p += n + 2
        path = f'{path}/{name}' if name else path
        if fl & 1:
            cnt, = struct.unpack_from('<i', h, p); p += 4
            for _ in range(cnt): p = entry(p, path)
            return p
        pos = struct.unpack_from('<d', h, p)[0] if fl & 2 else struct.unpack_from('<i', h, p)[0]; p += 8 if fl & 2 else 4
        n, _ = struct.unpack_from('<iI', h, p)
        out.append((path, size + int(pos), n))
        return p + 8
    try: end = entry(64 if head[3] else 0, '')
    except (IndexError, struct.error, UnicodeDecodeError, RecursionError): return None
    return out if h[end:end + 4] == b'DATA' else None

def heaps_shaders(d, label):
    """Heaps' hxsl.CacheFile for the Switch (Dead Cells' shaders.cache.nx): a table of programs, then each stage's GLSL; a GLSL that was compiled ends with a comment holding the base64 of its
    GLSLC output, //BIN=<base64>#. Dead Cells: 1,222 of its 1,271 sources have one, the others are vertex shaders the outputs already hold, since an output is the whole program"""
    found = []
    for m in re.finditer(rb'//BIN=([A-Za-z0-9+/]+={0,2})#', d):
        found += glslc_shaders(base64.b64decode(m[1]), f'{label}@{m.start():#x}', need=False)
    if not found: red(f'{label}: no GLSLC output in //BIN= comments')
    return found

HVP6 = b'\0\0\x06\0\0\0\0\0'
HVP_HEADER = struct.Struct('<8sIII')
HVP_ENTRY = struct.Struct('<7I')


def hvp_shaders(path, label):
    """Read the .zfx effects in a Godot HVP archive. Switch effects store the NVN code area immediately before its control section."""
    from forge import lzo1x

    found = []
    with open(path, 'rb') as f:
        end = f.seek(0, os.SEEK_END)
        f.seek(0)
        _, count, _, name_size = HVP_HEADER.unpack(f.read(HVP_HEADER.size))
        index_end = HVP_HEADER.size + name_size + count * HVP_ENTRY.size
        if index_end > end:
            red(f'{label}: HVP index runs past the archive')
        names = f.read(name_size)
        index = f.read(count * HVP_ENTRY.size)
        for _, flags, _, size, name_at, offset, stored in HVP_ENTRY.iter_unpack(index):
            if flags == 4:
                continue
            name_end = names.find(b'\0', name_at)
            if name_end < 0:
                red(f'{label}: invalid HVP name offset {name_at:#x}')
            name = names[name_at:name_end]
            if not name.endswith(b'.zfx'):
                continue
            where = f'{label}#HVP@{offset:#x}/{name.decode("utf-8")}'
            if not (index_end <= offset and 0 < stored <= end - offset and 0 < size < 1 << 28):
                red(f'{where}: invalid HVP effect size or location')
            f.seek(offset)
            body = f.read(stored)
            if flags == 1:
                body = lzo1x(body, size)
            if flags not in (0, 1) or len(body) != size or body[4:8] != b'SERZ':
                red(f'{where}: invalid HVP effect encoding')
            for match in re.finditer(re.escape(CTL_MAGIC), body):
                c = match.start()
                if c + 0x760 > len(body):
                    continue
                code_size, = struct.unpack_from('<I', body, c + 0x704)
                k = c - code_size
                if k < 8 or body[k:k + 4] != GFX_MAGIC:
                    continue
                lengths = struct.unpack_from('<II', body, k - 8)
                control_size, = struct.unpack_from('<I', body, c + 0x20)
                if lengths != (code_size, control_size) or not 0x760 <= control_size <= len(body) - c:
                    red(f'{where}: invalid NVN stage lengths at {k:#x}')
                ctl, code = body[c:c + lengths[1]], body[k:c]
                stage = glslc_stage(ctl, code)
                why = check(where, stage, ctl, code) if stage else 'unknown NVN stage'
                if why:
                    red(f'{where}: {why}')
                found.append((f'{where}@{k:#x}', stage, ctl, code))
    return found


GODOT_PCK3 = b'GDPC\x03\0\0\0'
GODOT_NVN_VARIANT = b'GRSC\x02\0\0\0NVNC\x02\0\0\0'


def godot_cache_shaders(data, label):
    """Read GDSC v4 variants and pair NVN stages by their specialization key inside each variant."""
    if data[:8] != b'GDSC\x04\0\0\0':
        red(f'{label}: expected a GDSC v4 shader cache')
    count, = field(data, '<I', 8, label)
    at = 12
    for variant in range(count):
        size, = field(data, '<I', at, label)
        body = span(data, at + 4, size, label)
        at += 4 + size
        if not body:   # disabled variant
            continue
        if not body.startswith(GODOT_NVN_VARIANT):
            red(f'{label}: variant {variant} has an unsupported shader binary')
        end = len(GODOT_NVN_VARIANT)
        for match in re.finditer(re.escape(ZSTD_MAGIC), body):
            offset = match.start()
            if offset & 3 or offset < end + 16:
                continue
            key, stored, compression, raw = struct.unpack_from('<4I', body, offset - 16)
            if compression != 1 or not 0 < stored <= len(body) - offset or not 0 < raw <= 16 << 20:
                continue
            end = offset + stored
            shader = zstd_block(body[offset:end], raw)
            if shader.startswith(GLSLC_MAGIC):   # the cache also stores the intermediate SPIR-V
                where = f'{label}#GLSLC@{variant}.{key:08x}#var'
                for _, stage, ctl, code in glslc_shaders(shader, where):
                    yield where, stage, ctl, code
    if at != len(data):
        red(f'{label}: unexpected data after the last shader variant')


def godot_pck_shaders(path, label):
    """Read only shader cache members from a standalone Godot PCK v3 with an unencrypted index."""
    found = []
    with open(path, 'rb') as f:
        end = f.seek(0, os.SEEK_END)
        f.seek(0)
        head = f.read(40)
        flags, base, index = field(head, '<IQQ', 20, label)
        if flags != 2:
            red(f'{label}: unsupported Godot PCK v3 flags {flags:#x}')
        if not len(head) <= base <= index <= end - 4:
            red(f'{label}: invalid Godot PCK index or data offset')
        f.seek(index)
        count, = field(f.read(4), '<I', 0, label)
        if count > (end - f.tell()) // 40:
            red(f'{label}: Godot PCK directory count exceeds file bounds')
        caches = []
        for _ in range(count):
            length, = field(f.read(4), '<I', 0, label)
            if not 0 < length <= end - f.tell() - 36:
                red(f'{label}: invalid Godot PCK path length')
            name = f.read(length).rstrip(b'\0')
            offset, size, entry_flags = field(f.read(36), '<QQ16xI', 0, label)
            if name.endswith(b'.nvn.cache') and name.startswith((b'.godot/shader_cache/', b'res://.godot/shader_cache/')):
                if entry_flags or not 0 < size <= index - base - offset:
                    red(f'{label}: invalid Godot PCK shader cache member {name!r}')
                caches.append((name.removeprefix(b'res://').decode('utf-8'), offset, size))
        for name, offset, size in caches:
            f.seek(base + offset)
            found.extend(godot_cache_shaders(f.read(size), f'{label}/{name}'))
    return found


UE_TAG ={'SV': 'vs', 'SH': 'hs', 'SD': 'ds', 'SG': 'gs', 'SP': 'ps', 'SC': 'cs'}
UE_RT_TAG = {b'S3': 6, b'S2': 7, b'S1': 8}   # ray generation, miss, and hit group
UE_SAGE_FREQ_UE5 = {0: 'vs', 1: 'ms', 2: 'ts', 3: 'ps', 4: 'gs', 5: 'cs'}
UE_SAGE_FREQ_UE4_MESH = {0: 'vs', 1: 'ms', 2: 'ts', 3: 'hs', 4: 'ds', 5: 'ps', 6: 'gs', 7: 'cs'}   # UE4 with Mesh/Amplification before Hull/Domain (FINAL FANTASY VII REBIRTH, UE 4.26.1)
def main_imports(img):   # the names main imports (its dynamic symbols)
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../tools')); import nso_syms
    return {s for s, defined, _ in nso_syms.dynsyms(img) if not defined}

def glslc_module(exefs):   # a module of the profile's that defines glslcCompile, beside main in its ExeFS (profile_guess.py build_sources); None: main's import is never bound
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../tools')); import nso_syms
    for m in GAME.words('modules', 'main'):
        p = os.path.join(exefs, m)
        if m != 'main' and os.path.exists(p) and any(s == 'glslcCompile' and defined for s, defined, _ in nso_syms.dynsyms(nso_image(p))): return m
    return None

def _read_exact_pipe(stream, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk: return None
        buf.extend(chunk)
    return bytes(buf)

def dxlib_glsl_shaders(img, label):
    """Extract DxLib LZ-compressed GLSL sources from main and compile them offline through the game's own GLSLC module (DM_GLSLC_SERVE)."""
    import dxlib_shaders
    sources = dxlib_shaders.dxlib_glsl_sources(img)
    if not sources:
        return []
    host, mods = os.environ.get('DM_OODLE_HOST'), os.environ.get('DM_OODLE_MODULES')
    if not host or not mods:
        red(f'{label}: main holds {len(sources)} DxLib compressed GLSL shaders: set DM_OODLE_HOST and DM_OODLE_MODULES to compile them with DM_GLSLC_SERVE')
    workers = max(1, min(int(os.environ.get('J', '8')), 8, len(sources)))
    slices = [sources[i::workers] for i in range(workers)]
    env = dict(os.environ, DM_GLSLC_SERVE='1')
    def run_slice(batch):
        import tempfile
        err = tempfile.TemporaryFile()
        p = subprocess.Popen([host, mods], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, env=env)
        assert p.stdin is not None and p.stdout is not None
        out = []
        failed = None
        try:
            for src_label, stage, src in batch:
                p.stdin.write(struct.pack('<II', stage, len(src)))
                p.stdin.write(src)
                p.stdin.flush()
                hdr = _read_exact_pipe(p.stdout, 4)
                if hdr is None:
                    failed = f'DM_GLSLC_SERVE exited while compiling {label}#{src_label}'
                    break
                olen, = struct.unpack('<I', hdr)
                if not olen:
                    failed = f'DM_GLSLC_SERVE failed to compile {label}#{src_label} (stage {stage})'
                    break
                data = _read_exact_pipe(p.stdout, olen)
                if data is None:
                    failed = f'DM_GLSLC_SERVE truncated output for {label}#{src_label}'
                    break
                out.extend(glslc_shaders(data, f'{label}#{src_label}', need=True, offsets=(0,)))
        finally:
            _oodle_close(p)
            err.seek(0)
            err_text = err.read().decode('utf-8', 'replace')
            err.close()
        if failed:
            tail = '\n'.join(err_text.splitlines()[-12:])
            red(f'{failed}\n{tail}' if tail else failed)
        return out
    found = []
    if workers == 1:
        found.extend(run_slice(slices[0]))
    else:
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            for chunk in ex.map(run_slice, slices):
                found.extend(chunk)
    return found

def ue_shaders(d, label):
    """An Unreal Engine shader code archive with every shader decoded (Octopath Traveler 0: the two .ushaderbytecode files of its pak, whose shaders are Oodle-compressed; the NSP script decodes them
    on the Mac with the game's own Oodle, uepak.py): each shader is an LSLG record holding one stage's code area and control section (uepak.lslg); the stage is the record's tag (SV vertex,
    SP pixel, SC compute), checked against the archive entry's frequency. The engine combines vertex and pixel shaders per draw, so they are paired as single-stage programs (separable_pairs).
    Unreal Engine 5.6 for the Switch 2 (Orbitals: SF_GLSL_SWITCH2 / SP_GLSL_SWITCH2) keeps NVN2 records with no LSLG in the archives, as 5.4's cooked packages do (uepak.sage_record): the stage is
    then the record's own (nvn2_stage), checked against a single consistent EShaderFrequency table for the archive — either UE5's (1/2 mesh/amplification, 3 pixel, 4 geometry, 5 compute) or UE4 with
    mesh/amplification before hull/domain (FINAL FANTASY VII REBIRTH, UE 4.26.1: 1/2 mesh/amplification, 3/4 hull/domain, 5 pixel, 6 geometry, 7 compute).
    LSLG ray shaders for NVN2 can pack multiple modules into one archive entry. Each module is keyed and validated independently.
    Untagged Switch records (uepak.raw_record) take their stage directly from the archive's frequency using the Unreal 4 numbering."""
    a, out = uepak.archive(d), []
    sage_freq = UE_SAGE_FREQ_UE4_MESH if any(
        fr in (6, 7) and not (d[a['code'] + off:a['code'] + off + 4] == b'LSLG' and d[a['code'] + off + 4:a['code'] + off + 6] in UE_RT_TAG)
        for off, _, _, fr in a['shaders']
    ) else UE_SAGE_FREQ_UE5
    for i, (off, size, raw, fr) in enumerate(a['shaders']):
        if size != raw: red(f'{label}: shader {i} is still compressed (an archive the NSP script has not decoded)')
        s = d[a['code'] + off:a['code'] + off + size]
        rt_frequency = UE_RT_TAG.get(s[4:6]) if s.startswith(b'LSLG') else None
        if rt_frequency is not None:
            if rt_frequency != fr: red(f'{label}: shader {i} has ray tag {s[4:6]!r} but frequency {fr}')
            modules = uepak.lslg_rt_records(s)
            if modules is None: red(f'{label}: shader {i} has invalid LSLG ray module ranges')
            for j, (ctl, code) in enumerate(modules):
                where = f'{label}#UE{i}#RT{j}'
                if why := check(where, 'rt', ctl, code): red(f'{where}: {why}')
                out.append((where, 'rt', ctl, code))
            continue
        rec = uepak.lslg(s)
        if rec:
            tag, ctl, code = rec; st = UE_TAG.get(tag)
            if not st or uepak.FREQ.get(fr) != st: red(f'{label}: shader {i} has tag {tag} but frequency {fr}')
        else:
            sage = uepak.sage_record(s)
            if sage:
                _, ctl, code = sage; st = nvn2_stage(ctl, code)
                if sage_freq.get(fr) != st: red(f'{label}: shader {i} is a {st} shader but has frequency {fr}')
            else:
                sections = uepak.raw_record(s)
                if sections is None: red(f'{label}: shader {i} has no recognized Unreal shader record layout')
                ctl, code = sections; st = uepak.FREQ.get(fr)
                if not st: red(f'{label}: shader {i} has frequency {fr}')
        why = check(label, st, ctl, code)
        if why: red(f'{label}: shader {i} ({st}): {why}')
        out.append((f'{label}#UE{i}', st, bytes(ctl), bytes(code)))
    return out

def var_pairs(found):
    """(vertex or mesh key, pixel key) within the same BNSH variation; (vertex key, pixel key, 'prog') within the same BAHS program variation (bahs_variations).
    The tables stay separate; dmsh_build.py pads against both, as the pipeline prebuild uses both. A mesh shader is the stage before the pixel shader as a vertex shader is
    (NVN2: Ocarina of Time's foliage meshes leave locations unwritten that their pixel shaders read, which dmsh_meshstage.to_stage pads).
    (vertex key, geometry key, 'geo') within the same variation: geo_pairs.tsv (BNSH variations and other archives that hold whole programs; bahs_variations maps only
    vertex and pixel binaries, so a BAHS geometry shader still waits for a G row), the pairs dmsh_build.py builds a mesh library for when the geometry shader is a lean
    passthrough (dmsh_chain.mesh_pairs). Before, only the pairs a recording had drawn got one, so each new variation a game reached was drawn through the slow compute path first
    (Donkey Kong Bananza's SilverStarMaterial var18 and var28 with kernel 5d537f7630ec3671, Sublayer 1200).
    (task key or '-', mesh key, pixel key or '-', 'mesh') within the same variation: mesh_pairs.tsv, for the offline and device prebuild of Metal 4 mesh pipeline bases."""
    var = collections.defaultdict(dict)
    for where, st, ctl, code in found:
        g = where if '#var' in where else BAHS_VAR.get(where)
        if g: var[g][st] = skey(ctl, code)
    return ({(v[st], v['ps']) + (('prog',) if '#BAHS#prog' in g else ()) for g, v in var.items() for st in ('vs', 'ms') if st in v and 'ps' in v}
            | {(v['vs'], v['gs'], 'geo') for v in var.values() if 'vs' in v and 'gs' in v}
            | {(v.get('ts', '-'), v['ms'], v.get('ps', '-'), 'mesh') for v in var.values() if 'ms' in v})

def unreadable_why(e, name):
    why = str(e).removeprefix('[RED] ') if isinstance(e, SystemExit) else f'{type(e).__name__}: {e}'
    return why if why.lstrip('/').startswith(name.lstrip('/')) else f'{name}: {why}'   # most red lines name the file already

class DeferredUnity:
    """Unity scan inputs to retry after collecting type trees from other files."""

    def __init__(self, args, trees):
        self.args = args
        self.trees = trees

def _filter_target_nvn2(res, want_nvn2):
    rel, uniq, pr, extra = res
    if want_nvn2 is None or not uniq or isinstance(extra, (DeferredUnity, tuple)): return res
    kept = {k: v for k, v in uniq.items() if (v[2].is_nvn2 if isinstance(v[2], SpoolRef) else bool(nvn2_ctl(v[2]))) == want_nvn2}
    if len(kept) == len(uniq): return res
    pr = {p for p in pr if all(k == '-' or k in kept for k in (p[:3] if len(p) == 4 else p[:2]))}
    return rel, kept, pr, extra


def _filter_sibling_nvn2(res):
    return _filter_target_nvn2(res, True)


def scan_file(args):
    """→ (relative path, {key: …}, pairs, extra); extra = Unity type trees, a DeferredUnity scan, or ('unreadable', first reason, files left out).
    A file no reader can read (a format revision the reader does not know: its red line, or the exception it raised) is left out, and the split goes on: one such
    archive used to end the whole split with nothing written (PR #282: one of Mario Strikers: Battle League's 879 Next Level Games archives). main reports them"""
    try:
        res = scan_file_in(args)
        want = True if args[1].startswith('program/') else TARGET_NVN2
        rel, uniq, pr, extra = _filter_target_nvn2(res, want)
        if SPOOL_DIR is not None and uniq and not isinstance(extra, (DeferredUnity, tuple)):
            uniq = {k: v if isinstance(v[2], SpoolRef) else _spool_put(*v) for k, v in uniq.items()}
        if _SPOOL_FH is not None:
            _SPOOL_FH.flush()
        return rel, uniq, pr, extra
    except (Exception, SystemExit) as e:   # red() is a SystemExit
        why = unreadable_why(e, args[1])
        print(f'[RED] {why} (its shaders are left out)', flush=True)
        return args[1], {}, set(), ('unreadable', why, 1)

RDHS, FZLC = b'RDHS', b'FZLC'
RDHS_SWITCH2 = RDHS + struct.pack('<I', 5)
RDHS_MATERIAL = RDHS + struct.pack('<I', 10)
RDHS_STATIC = RDHS + struct.pack('<I', 8)

def rdhs_nvn2_payload(d, payload, end, where):
    code_at = payload + 0x30
    if code_at > end: red(f'{where}: truncated shader descriptor')
    nk, nc = struct.unpack_from('<II', d, payload + 8)
    entries, = struct.unpack_from('<I', d, payload + 0x2c)
    if nc < NVN2_KEY_CTL or nk < 4 or end - code_at != nk + nc + 3 * entries:
        red(f'{where}: inconsistent payload, code, control or metadata lengths')
    c = code_at + nk
    code, ctl = d[code_at:c], d[c:c + nc]
    if not nvn2_ctl(ctl) or struct.unpack_from('<I', ctl, 0x30)[0] != nc:
        red(f'{where}: invalid NVN2 control section')
    st = nvn2_stage(ctl, code)
    if not st: red(f'{where}: unrecognized NVN2 shader stage')
    if st in ('vs', 'hs', 'ds', 'gs', 'ps') and nk < 0x80: red(f'{where}: truncated NVN2 graphics header')
    if why := check(where, st, ctl, code): red(f'{where}: {why}')
    return c, st, ctl, code

def rdhs_switch2_shaders(d, label):
    """Version 5 keeps the same NVN2 descriptor in two different record streams. The material cache repeats its index offset in its footer and zlib-compresses each payload.
    The static cache stores payloads as they are and gives the record count in its 28-byte footer."""
    index, = field(d, '<Q', len(d) - 16, label)
    material = len(d) >= 32 and index == struct.unpack_from('<Q', d, len(d) - 32)[0]
    if material:
        if not 0 < index <= len(d) - 32: red(f'{label}: invalid material index offset {index:#x}')
        end = index
    else:
        end = len(d) - 28
        count, = field(d, '<I', end, label)
        if count > end // 20: red(f'{label}: invalid static shader count {count}')
    out, at = [], 0
    while at < end:
        where = f'{label} RDHS record at {at:#x}'
        if material:
            pos = at + 17
            if pos > end: red(f'{where}: truncated material record header')
            flag, raw, size = struct.unpack_from('<BII', d, at + 8)
            if flag != 1 or not 0 < size <= end - pos: red(f'{where}: invalid compressed record flag {flag} or length {size}')
            decoder = zlib.decompressobj()
            try: body = decoder.decompress(d[pos:pos + size], raw + 1)
            except zlib.error as e: red(f'{where}: invalid zlib stream ({e})')
            if not decoder.eof or decoder.unused_data or len(body) != raw:
                red(f'{where}: zlib stream does not match the declared lengths')
            _, st, ctl, code = rdhs_nvn2_payload(body, 0, raw, where)
        else:
            pos = at + 20
            if pos > end: red(f'{where}: truncated static record header')
            size, = struct.unpack_from('<I', d, at + 16)
            if size > end - pos: red(f'{where}: payload runs past the static footer')
            _, st, ctl, code = rdhs_nvn2_payload(d, pos, pos + size, where)
        out.append((f'{label}#RDHS5@{at:#x}', st, ctl, code))
        at = pos + size
    if not material and len(out) != count: red(f'{label}: read {len(out)} static shaders, expected {count}')
    return out

def rdhs_nvn2_shaders(d, label, static):
    """REDengine 4's Switch 2 shader caches. Each record has a key (8 bytes for static, 16 for material), a u32 payload length, then a 0x30-byte descriptor,
    the NVN2 code and control bytes, and three-byte metadata entries. The descriptor has the two GPU lengths at +8 and the entry count at +0x2c.
    The version 10 material footer points at the index after the shaders. Version 8 static caches put metadata before the shaders and give their count in the footer."""
    if static:
        end = len(d) - 32
        count, = field(d, '<I', end + 4, label)
        if not 0 < count <= end // (0x3c + NVN2_KEY_CTL + 4): red(f'{label}: invalid static shader count {count}')
        # The static footer gives no shader start. Find the first control section with a matching record header, then walk every record to the footer.
        at = 0
        magic = CTL_MAGIC + b'\xc9\0\0\0'
        while (c := d.find(magic, at, end - NVN2_KEY_CTL + len(magic))) >= 0:
            at = c + len(magic)
            nc, nk = struct.unpack('<I16xI', d[c + 0x30:c + 0x48])
            start = c - nk - 0x3c
            if start < 0 or nc < NVN2_KEY_CTL or nk < 4: continue
            size, _, code_len, ctl_size = struct.unpack('<IQII', d[start + 8:start + 28])
            if (nk, nc) == (code_len, ctl_size) and c + nc <= start + 12 + size <= end:
                at = start
                break
        else:
            red(f'{label}: cannot find the first static shader record')
        key_size = 8
    else:
        footer = len(d) - 48
        end, = field(d, '<Q', footer + 8, label)
        if not 0 < end <= footer: red(f'{label}: invalid material index offset {end:#x}')
        at, key_size = 0, 16
    out = []
    while at < end:
        where = f'{label} RDHS record at {at:#x}'
        payload = at + key_size + 4
        if payload + 0x30 > end: red(f'{where}: truncated shader descriptor')
        size, = struct.unpack('<I', d[payload - 4:payload])
        nxt = payload + size
        if nxt > end or size < 0x30:
            red(f'{where}: inconsistent payload, code, control or metadata lengths')
        c, st, ctl, code = rdhs_nvn2_payload(d, payload, nxt, where)
        out.append((f'{label}#RDHS4@{c:#x}', st, ctl, code))
        at = nxt
    if static and len(out) != count: red(f'{label}: read {len(out)} static shaders, expected {count}')
    return out

def rdhs_shaders(path, label):
    """REDengine 3's shader caches (The Witcher 3: Wild Hunt — Complete Edition, shadernx.cache in content/content0, content/patch0 and each DLC's content/: 28,491 material shaders).
    From +0, records {u64 hash, u8 1, u32 raw length, u32 stored length, then one zstd frame of the stored length}; each frame is one whole GLSLC output. The records end where the index
    (material and technique names with their record hashes) begins: the 16-byte footer is {u64 index offset, 'RDHS', u32 version 3}. The records must end exactly at the index"""
    zstd = zstd_mod(); out = []
    with open(path, 'rb') as f:
        size = f.seek(0, 2); f.seek(size - 16); idx, magic, ver = struct.unpack('<Q4sI', f.read(16))
        if magic != RDHS or ver != 3 or not 0 <= idx <= size - 16: red(f'{label}: footer {magic!r} version {ver}, index {idx:#x}: not a version 3 RDHS shader cache')
        f.seek(0); d = f.read(idx)
    pos = n = 0
    while pos < idx:
        where = f'{label}: record {n} at {pos:#x}'
        if pos + 17 > idx: red(f'{where}: header runs past the index at {idx:#x}')
        flag, raw, stored = struct.unpack_from('<BII', d, pos + 8)
        start, end = pos + 17, pos + 17 + stored
        if flag != 1 or stored < 4 or end > idx or d[start:start + 4] != ZSTD_MAGIC:
            red(f'{where}: flag {flag}, stored {stored}, not a zstd frame inside the records')
        try: blob = zstd.decompress(d[start:end])
        except zstd.ZstdError as e: red(f'{where}: invalid zstd frame ({e})')
        if len(blob) != raw: red(f'{where} decompresses to {len(blob)} bytes, its header says {raw}')
        got = glslc_shaders(blob, f'{label}@{pos:#x}', need=False)
        if not got: red(f'{where} holds no whole GLSLC output')
        out += got; pos = end; n += 1
    return out

def fzlc_shaders(path, label):
    """REDengine 3's static shader cache (staticshadernx.cache in content/content0: the 619 engine shaders, lighting, post-processing and all 46 compute shaders; the DLC copies are empty 804-byte
    stubs). Header {'FZLC', u32 chunk count, u32 first chunk's offset}, then per chunk {u32 stored length, u32 raw length, u32 next chunk's offset}; each chunk is one zstd frame of at most 1 MiB.
    The GLSLC outputs run across chunk boundaries, so the chunks are joined before the outputs are read"""
    zstd = zstd_mod()
    with open(path, 'rb') as f: d = f.read()
    count, at = field(d, '<II', 4, label)
    if 12 + 12 * count > at or at > len(d): red(f'{label}: {count} chunks with data at {at:#x} in {len(d)} bytes')
    parts = []
    for i in range(count):
        stored, raw, nxt = struct.unpack_from('<3I', d, 12 + 12 * i)
        where = f'{label}: chunk {i} at {at:#x}'
        if not stored:
            if raw: red(f'{where}: {raw} decoded bytes but no stored data')
            continue
        # a chunk whose stored length equals its raw length is kept uncompressed (the DLC stubs: one 28-byte chunk, next offset 0)
        end = at + stored
        if end > len(d) or i + 1 < count and nxt != end: red(f'{where}: stored {stored}, next {nxt:#x}: inconsistent')
        p = d[at:end]
        if stored != raw:
            if not p.startswith(ZSTD_MAGIC): red(f'{where}: compressed data has no zstd frame header')
            try: p = zstd.decompress(p)
            except zstd.ZstdError as e: red(f'{where}: invalid zstd frame ({e})')
        if len(p) != raw: red(f'{where} decompresses to {len(p)} bytes, its entry says {raw}')
        parts.append(p); at = end
    return glslc_shaders(b''.join(parts), label, need=False)

def shadercache_nx_framing(d):
    """The block framing of a RomFS shadercache.nx / startupshadercache.nx, or None when the file is not one. Two exist: version 13's blocks are
    {u32 stored length, one zlib stream} (BioShock Remastered), version 28's are {u32 stored length, u32 raw length, one zlib stream} (BioShock 2 Remastered;
    its raw length varies: 32 KiB in shadercache.nx, 30,178 B in startupshadercache.nx). The table is walked without inflating it: every stored length in range
    (and raw length in range for v28), every block starting with a valid RFC 1950 zlib header, and the last block ending exactly at the file's end. Returns the
    bytes before each block's stream (4 or 8)"""
    if len(d) < 16: return None
    ver, count = struct.unpack_from('<II', d, 0)
    if not 1 <= ver <= 0x100 or not 1 <= count <= 1 << 20: return None
    for word in (4, 8):
        at, ok = 8, True
        for _ in range(count):
            if at + word > len(d): ok = False; break
            stored, = struct.unpack_from('<I', d, at)
            if word == 8:
                raw, = struct.unpack_from('<I', d, at + 4)
                if not 1 <= raw <= 1 << 24: ok = False; break
            body = at + word
            if stored < 8 or body + stored > len(d) or not _zlib_header(d, body): ok = False; break
            at = body + stored
        if ok and at == len(d): return word
    return None

def is_shadercache_nx(d): return shadercache_nx_framing(d) is not None

def shadercache_nx(d, label, need=True):
    """The NVN graphics programs of shadercache.nx / startupshadercache.nx (Blind Squirrel's Unreal Engine 3 Switch ports: BioShock Remastered v13, 5,557 zlib blocks
    joining to 182,079,141 bytes / 20,419 distinct keys; BioShock 2 Remastered v28, 20,376 keys across shadercache.nx and startupshadercache.nx). Records are
    {16-byte header: u32 control length, u32 code length, u32, u32}, code area, control section, and cross block boundaries (2,622 in BioShock Remastered), so blocks
    are joined before scanning. The header's control length is the record's own (0x880..0x970, including per-record descriptors past 0x880), while NVN's control section
    declares 0x880 at +0x20 and that is what the host hashes. A candidate control magic is accepted only when the header's code length matches, the code area starts with
    GFX_MAGIC, and check() passes. When need=False (generic dispatch in scan_file_in), a valid chunked-zlib file with no NVN records returns [] instead of failing red"""
    ver, count = field(d, '<II', 0, label)
    word = shadercache_nx_framing(d)
    if word is None: red(f'{label}: {ver} version, {count} blocks that do not fill the file')
    parts, at = [], 8
    for i in range(count):
        where = f'{label}: block {i} at {at:#x}'
        stored, = field(d, '<I', at, where)
        raw = field(d, '<I', at + 4, where)[0] if word == 8 else None
        body = span(d, at + word, stored, where)
        if not _zlib_header(body, 0): red(f'{where}: {stored} stored bytes that are not a zlib stream')
        try: part = zlib.decompress(body)
        except zlib.error as e: red(f'{where}: invalid zlib stream ({e})')
        if raw is not None and len(part) != raw: red(f'{where}: decompresses to {len(part)} bytes, its header says {raw}')
        parts.append(part); at += word + stored
    if at != len(d): red(f'{label}: {count} blocks end at {at:#x}, the file is {len(d):#x} bytes')
    s = b''.join(parts)
    out, off = [], 0
    while (c := s.find(CTL_MAGIC, off)) >= 0:
        off = c + 4
        if c + 0x708 > len(s): break
        n, = struct.unpack_from('<I', s, c + 0x704)
        start = c - n
        if n < 0x40 or start < 16: continue
        nctl, ncode = struct.unpack_from('<II', s, start - 16)
        if ncode != n or not 0x880 <= nctl <= 0x1000 or c + 0x880 > len(s): continue   # a control magic in code or descriptor bytes, not a record
        code, ctl = s[start:c], s[c:c + 0x880]
        if code[:4] != GFX_MAGIC: continue
        st = sph_stage(code)
        if st is None or st == 'cs': red(f'{label}#NXBLK@0x{c:x}: stage {st} with a graphics code area')
        why = check(label, st, ctl, code)
        if why: red(f'{label}#NXBLK@0x{c:x}: {why}')
        out.append((f'{label}#NXBLK@0x{c:x}', st, ctl, code))
    if not out and need: red(f'{label}: {ver} version, {count} blocks, no NVN record')
    return out

BSA105 = b'BSA\0i\0\0\0'
FXP_RECORD = 0x11223344

def fxp_shaders(d, label):
    """Creation Engine Switch shader packs. Groups have one compute count, or vertex and pixel counts followed by each stage's records in order.
    Each record starts with a marker, body length and permutation key, followed by stage-specific metadata and a body with control/code offsets and lengths.
    Switch 2 keeps the same record framing with an NVN2 control section instead of the longer NVN1 section."""
    out, at = [], 0
    while at < len(d):
        count, next_word = field(d, '<II', at, label)
        if next_word == FXP_RECORD:
            stages = (('cs', count, 0x30),)
            at += 4
        else:
            stages = (('vs', count, 0x28), ('ps', next_word, 0x50))
            at += 8
        for stage, count, header in stages:
            for _ in range(count):
                where = f'{label}#FXP@{at:#x}'
                magic, length = field(d, '<II', at, where)
                if magic != FXP_RECORD: red(f'{where}: invalid shader record marker')
                body = span(d, at + header, length, where)
                co, cn, ko, kn = field(body, '<4I', 0, where)
                if co != 16 or ko != co + cn or not kn or ko + kn != len(body):
                    red(f'{where}: inconsistent control and code ranges')
                ctl, code = body[co:ko], body[ko:]
                nvn2 = nvn2_ctl(ctl)
                if not nvn2 and cn < 0x760:
                    red(f'{where}: NVN1 control section is too short')
                length_at = 0x30 if nvn2 else 0x20
                if field(ctl, '<I', length_at, where)[0] != cn or glslc_stage(ctl, code) != stage:
                    red(f'{where}: control length or stage disagrees with the record')
                if why := check(where, stage, ctl, code): red(f'{where}: {why}')
                out.append((where, stage, ctl, code))
                at += header + length
    if not out: red(f'{label}: no shader records')
    return out

def bsa_shaders(path, label):
    """BSA v105 stores directory offsets biased by the size of the filename table. Read metadata first so meshes, textures and audio need no scan."""
    with open(path, 'rb') as f:
        _, _, index, flags, ndirs, nfiles, dirs_size, names_size, _ = field(f.read(36), '<4s8I', 0, label)
        if flags & 3 != 3: return []   # no directory or file names to identify the shader members
        size = f.seek(0, 2)
        dirs_end = index + 24 * ndirs
        names_at = dirs_end + ndirs + dirs_size + 16 * nfiles
        if index < 36 or names_at + names_size > size: red(f'{label}: BSA index outside the archive')
        f.seek(index)
        index_data = f.read(names_at + names_size - index)
        # The declared filename table can include zero padding after its last name.
        *names, padding = index_data[names_at - index:].split(b'\0', nfiles)
        if len(names) != nfiles or not all(names) or padding.strip(b'\0'):
            red(f'{label}: invalid BSA filename table')
        files, out = 0, []
        for _, count, offset in struct.iter_unpack('<QI4xQ', index_data[:dirs_end - index]):
            folder = offset - names_size - index
            if folder < dirs_end - index or folder >= names_at - index:
                red(f'{label}: BSA directory outside the folder table')
            records = folder + 1 + index_data[folder]
            if records + 16 * count > names_at - index or files + count > nfiles:
                red(f'{label}: BSA file records outside the index')
            for i, name in enumerate(names[files:files + count]):
                if not name.lower().endswith(b'.fxp'): continue
                stored, at = field(index_data, '<II', records + 16 * i + 8, label)
                compressed = bool(stored & (1 << 30)) != bool(flags & 4)
                stored &= (1 << 30) - 1
                where = f'{label}/{name.decode("utf-8", "replace")}'
                if at < names_at + names_size or not 0 < stored <= size - at:
                    red(f'{where}: BSA member outside the archive')
                f.seek(at)
                body = f.read(stored)
                if flags & 0x100: body = span(body, 1 + body[0], len(body) - 1 - body[0], where)
                if compressed:
                    import lz4.frame
                    raw, = field(body, '<I', 0, where)
                    z = lz4.frame.LZ4FrameDecompressor()
                    body = z.decompress(body[4:], max_length=raw + 1)
                    if len(body) != raw or not z.eof or z.unused_data: red(f'{where}: invalid BSA LZ4 member')
                out.extend(fxp_shaders(body, where))
            files += count
        if files != nfiles: red(f'{label}: BSA folder counts do not match the filename table')
        return out

PPKG2 = b'PPKG\x02\0\0\0'


def pfx_shaders(data, label):
    """KT Engine effects store each NVN stage as code followed by its control section."""
    if not data.startswith(b'UNDEFINDENDI'):
        red(f'{label}: missing PFX header')
    found = []
    for match in re.finditer(re.escape(CTL_MAGIC), data):
        end = match.start()
        where = f'{label}#PFX@{end:#x}'
        control = span(data, end, 0x880, where)
        length, = field(control, '<I', 0x704, where)
        code = span(data, end - length, length, where)
        stage = glslc_stage(control, code)
        if not stage or code[:4] not in (GFX_MAGIC, CS_MAGIC):
            red(f'{where}: invalid NVN code area')
        if why := check(where, stage, control, code):
            red(f'{where}: {why}')
        found.append((where, stage, control, code))
    return found


def ppkg_shaders(path, label):
    """Read PPKG version 2's variable-length index and decode only its effect members.

    The stored length excludes the PKGB prefix. Codec 0 stores raw bytes and
    codec 2 stores one LZ4 frame. Chunk patches use the same format as the base chunk.
    """
    import lz4.frame

    found = []
    with open(path, 'rb') as archive:
        size = archive.seek(0, 2)
        archive.seek(8)
        count, index_size = field(archive.read(8), '<II', 0, label)
        index_end = 0x30 + index_size
        if index_end > size or count > index_size // 84:
            red(f'{label}: invalid PPKG index bounds')
        archive.seek(0x30)
        index = archive.read(index_size)
        pos = 0
        for _ in range(count):
            name_size, = field(index, '<I', pos, label)
            name = span(index, pos + 4, name_size, label)
            pos += 4 + name_size
            entry = span(index, pos, 80, label)
            pos += len(entry)
            if not name.upper().endswith(b'.PFX'):
                continue
            member = name.decode('utf-8', errors='replace').replace('\\', '/')
            where = f'{label}/{member}'
            offset, stored, raw, codec = struct.unpack_from('<Q8xQQI', entry, 4)
            if offset < index_end or offset + 4 + stored > size:
                red(f'{where}: PPKG member exceeds archive bounds')
            archive.seek(offset)
            if archive.read(4) != b'PKGB':
                red(f'{where}: missing PPKG member marker')
            data = archive.read(stored)
            if codec == 2:
                decoder = lz4.frame.LZ4FrameDecompressor()
                try:
                    data = decoder.decompress(data, max_length=raw + 1)
                except (RuntimeError, OverflowError) as error:
                    red(f'{where}: invalid PPKG LZ4 frame: {error}')
                if not decoder.eof or decoder.unused_data:
                    red(f'{where}: PPKG member must contain exactly one LZ4 frame')
            elif codec != 0:
                red(f'{where}: unsupported PPKG codec {codec}')
            if len(data) != raw:
                red(f'{where}: PPKG member length does not match its index')
            found.extend(pfx_shaders(data, where))
        if pos != len(index):
            red(f'{label}: PPKG entry count does not match its index length')
    return found


BPAK_SHADER = struct.pack('<4s3I', b'BPAK', 1, 2, 1)


def bpak_shaders(path, label):
    """Read Jade's BPAK shader archive. Index offsets are relative to the 24-byte header.

    Each index row has a name kind byte (0 for a string), a length-prefixed name,
    then the unpacked and packed lengths, eight reserved bytes and a 64-bit offset.
    The 16-byte SBC header starts with the NVN stage, control length and code
    length. The code area and control section follow in that order.
    """
    found = []
    with open(path, 'rb') as archive:
        size = archive.seek(0, 2)
        archive.seek(0)
        header = archive.read(24)
        count, index_size = field(header, '<2I', 16, label)
        index_start = size - index_size
        if header[:16] != BPAK_SHADER or index_start < len(header) or not 0 < count <= index_size // 30:
            red(f'{label}: invalid BPAK shader archive header or index bounds')
        archive.seek(index_start)
        index = archive.read(index_size)
        pos = 0
        for _ in range(count):
            kind, name_size = field(index, '<BI', pos, label)
            if kind != 0 or not name_size:
                red(f'{label}: invalid BPAK shader member name at index offset {pos:#x}')
            pos += 5
            name = span(index, pos, name_size, label).decode('utf-8', errors='replace')
            pos += name_size
            where = f'{label}#BPAK@{name}'
            raw, stored, offset = field(index, '<2I8xQ', pos, where)
            pos += 24
            offset += len(header)
            if not 0 < stored <= index_start - offset or not 16 <= raw <= LZ4_MAX_RATIO * stored:
                red(f'{where}: invalid BPAK shader member range or length')
            archive.seek(offset)
            try:
                data = lz4_block(archive.read(stored), raw, check_size=False)
            except ValueError as error:
                red(f'{where}: invalid BPAK LZ4 block: {error}')
            stage_id, control_size, code_size = field(data, '<3I', 0, where)
            if len(data) != raw or 16 + code_size + control_size != raw:
                red(f'{where}: invalid SBC member length')
            code, control = data[16:16 + code_size], data[16 + code_size:]
            stage = ('vs', 'ps', 'gs', 'hs', 'ds', 'cs')[stage_id] if stage_id < 6 else None
            if stage is None or stage != glslc_stage(control, code) or code[:4] not in (GFX_MAGIC, CS_MAGIC):
                red(f'{where}: invalid SBC shader stage {stage_id}')
            if why := check(where, stage, control, code):
                red(f'{where}: {why}')
            found.append((where, stage, control, code))
        if pos != len(index):
            red(f'{label}: BPAK entry count does not match its index length')
    return found


KTGL_DATABIN = struct.pack('<4I', 1, 0x18, 1, 0)
KTGL_TDPACK = b'tdpack\0\0'
KTGL_LNK_MAGICS = (KTGL_TDPACK, G2S)


def is_ktgl_lnk(head, ext):
    return ext.lower() == '.lnk' and len(head) >= 16 and head[0:1] == b'b' and head[1:4].isdigit() and head[4:8] == b'\0\0\0\0'


def ktgl_lnk_inflate(data, offset, stored_size, raw_size, where, limit=None):
    """Inflate Team Ninja's 16-byte-aligned chunked zlib stream inside a .lnk archive."""
    out = bytearray()
    rel = 0
    want = raw_size if limit is None else min(raw_size, limit)
    while rel + 4 <= stored_size and len(out) < want:
        hdr, = field(data, '<I', offset + rel, where)
        rel += 4
        if not hdr or hdr & 0xffff0000:
            red(f'{where}: invalid lnk chunk header {hdr:#x}')
        if hdr & 0x8000:
            csize = hdr & 0x7fff
            if not csize or rel + csize > stored_size:
                red(f'{where}: invalid lnk compressed chunk size {csize:#x}')
            z = zlib.decompressobj()
            try:
                chunk = z.decompress(data[offset + rel:offset + rel + csize], raw_size - len(out) + 1 if limit is None else want - len(out))
            except zlib.error as error:
                red(f'{where}: invalid lnk zlib chunk: {error}')
            if limit is None and (not z.eof or z.unused_data):
                red(f'{where}: incomplete or trailing data in lnk zlib chunk')
            out += chunk
            rel += csize
        else:
            if rel + hdr > stored_size:
                red(f'{where}: invalid lnk raw chunk size {hdr:#x}')
            out += data[offset + rel:offset + rel + hdr]
            rel += hdr
        rel = (rel + 15) & ~15
    if limit is None and len(out) != raw_size:
        red(f'{where}: invalid lnk inflated size ({len(out):#x} != {raw_size:#x})')
    return bytes(out[:want]) if limit is not None else bytes(out)


def ktgl_lnk_shaders(path, label):
    """Read Team Ninja .lnk archives (DEAD OR ALIVE Xtreme 3 Scarlet). Only tdpack and G2S members hold GLSLC outputs."""
    from romfs import mmap

    found = []
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        if len(data) < 0x20:
            red(f'{label}: truncated lnk header')
        _, count, archive_size, align = field(data, '<8s3Q', 0, label)
        if archive_size != len(data) or not align or 0x20 + count * 32 > len(data):
            red(f'{label}: invalid lnk header')
        seen = set()
        for i in range(count):
            where = f'{label}#{i}'
            offset, raw_size, stored_size, flags = field(data, '<4Q', 0x20 + i * 32, where)
            if not raw_size:
                continue
            if not stored_size or offset + stored_size > len(data) or flags not in (0, 1):
                red(f'{where}: invalid lnk member range or flags {flags}')
            member = (offset, raw_size, stored_size, flags)
            if member in seen:
                continue
            seen.add(member)
            if flags == 0:
                if data[offset:offset + min(stored_size, 8)] not in KTGL_LNK_MAGICS:
                    continue
                body = data[offset:offset + stored_size]
            else:
                if ktgl_lnk_inflate(data, offset, stored_size, raw_size, where, limit=8) not in KTGL_LNK_MAGICS:
                    continue
                body = ktgl_lnk_inflate(data, offset, stored_size, raw_size, where)
            if GLSLC_MAGIC in body:   # tdpack also holds texture-only packages
                found.extend(glslc_shaders(body, where))
    return found


def ktgl_databin_shaders(path, label):
    """Read indexed Team Ninja streams. Only tdpack members contain GLSLC outputs."""
    from romfs import mmap

    found = []
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        start, length = field(data, '<2I', 0x10, label)
        end = start + length
        if start != 0x20 or end > len(data) or length < 16:
            red(f'{label}: invalid databin index range')
        count, map_offset, count_again = field(data, '<3I', start, label)
        if not count or count != count_again or map_offset != 16 + count * 4 or map_offset > length:
            red(f'{label}: invalid databin record table')
        table_end = start + map_offset
        # The index starts with an alias record and the first member. Their spacing identifies the compact 24-byte layout,
        # which stores two words before the offset. In the 32-byte layout the record pointer already names the offset.
        field_offset = 0
        if count > 1:
            first, second = field(data, '<2I', start + 16, label)
            if second - first == 24:
                field_offset = 8
        # The base puts the payload after the index. The update pads it to a 64 KiB boundary.
        aligned = (end + 0xffff) & ~0xffff
        payload = aligned if aligned <= len(data) and not any(data[end:aligned]) else end
        seen = set()
        for i in range(1, count):   # record zero is the alias table
            record, = field(data, '<I', start + 16 + i * 4, label)
            where = f'{label}#{i}'
            if not table_end <= record <= end - field_offset - 16:
                red(f'{where}: invalid databin record offset')
            # The wide layout's external path pointer sits 40 bytes past its sentinel offset and size.
            if not field_offset and record >= table_end + 40 and data[record - 40:record - 28] == b'\xff' * 12:
                continue
            offset, raw_size, stored_size = field(data, '<Q2I', record + field_offset, where)
            if not raw_size:
                continue
            at = payload + offset
            if not stored_size or at + stored_size > len(data):
                if field_offset:
                    # A compact external record can point into the name. The name starts after a descriptor with no payload offset.
                    name = data.rfind(b'rom:/', table_end + 24, record + 5)
                    if (name >= 0 and data[name - 24:name - 16] == b'\xff' * 8
                            and data.find(b'\0', name, record) < 0 <= data.find(b'\0', record, end)):
                        continue
                red(f'{where}: invalid databin member range')
            member = (at, raw_size, stored_size)
            if member in seen:
                continue
            seen.add(member)
            if raw_size == stored_size:
                if data[at:at + min(stored_size, 8)] != KTGL_TDPACK:
                    continue
                body = data[at:at + stored_size]
            else:
                probe = data[at:at + min(stored_size, 256)]
                if zlib.decompressobj().decompress(probe, 8) != KTGL_TDPACK:
                    continue
                z = zlib.decompressobj()
                body = z.decompress(data[at:at + stored_size], raw_size + 1)
                if not z.eof or z.unused_data or len(body) != raw_size:
                    red(f'{where}: invalid tdpack inflated size')
            if GLSLC_MAGIC in body:   # tdpack also holds texture-only packages
                found.extend(glslc_shaders(body, where))
    return found


SLCT_MAGIC = b'SLCT\x03\x10\0\0'
GENERIC_READ_MAX = 16 << 20   # scan_file_in's generic path maps a larger raw file and scans its embedded signatures in one chunked pass
SCAN_CHUNK = 16 << 20
GENERIC_NEEDLES = (b'BNSH\0\0\0\0', b'BAHS', GLSLC_MAGIC, MGFX, NEEDLE, SUMO_NX, NVNSH, NSGZ)   # the signatures scan_file_in looks for anywhere in a file
GENERIC_EMBEDDED = (SLCT_MAGIC, NSGZ, b'BNSH\0\0\0\0', NEEDLE, SUMO_NX, NVNSH, GLSLC_MAGIC)


class GenericHits:
    __slots__ = ('offsets', 'nxsh', 'has_ctl', 'has_mgfx')
    def __init__(self, offsets: dict[bytes, list[int]], nxsh: list[int], has_ctl: bool, has_mgfx: bool):
        self.offsets, self.nxsh, self.has_ctl, self.has_mgfx = offsets, nxsh, has_ctl, has_mgfx


def whole(d):
    """A file's bytes, read whole from its mapping (scan_file_in's generic path): for a reader that takes the file by its header"""
    return d if isinstance(d, bytes) else d[:]


def scan_generic_hits(f) -> GenericHits | None:
    """One streaming pass over a large raw file for every embedded signature scan_file_in and scan_blob look for.
    Returns None when none of GENERIC_NEEDLES occurs, else the candidate offsets (and bools for CTL_MAGIC / any MGFX)."""
    overlap = max(*map(len, GENERIC_EMBEDDED), len(MGFX) + 1, 4) - 1
    offsets: dict[bytes, list[int]] = {m: [] for m in GENERIC_EMBEDDED}
    offsets[MGFX] = []
    nxsh: list[int] = []
    has_needle = has_mgfx = has_ctl = False
    tail, at = b'', 0
    while block := f.read(SCAN_CHUNK):
        chunk = tail + block; base = at - len(tail); cut = len(tail); ln = len(chunk)
        for m in GENERIC_EMBEDDED:
            out = offsets[m]; mlen = len(m); pos = chunk.find(m)
            while pos >= 0:
                if pos + mlen > cut: out.append(base + pos)
                pos = chunk.find(m, pos + mlen)
        pos = chunk.find(MGFX)
        if pos >= 0:
            has_needle = has_mgfx = True
            while pos >= 0:
                if pos + 5 <= ln and pos + 5 > cut and chunk[pos + 4] in (5, 8, 10): offsets[MGFX].append(base + pos)
                pos = chunk.find(MGFX, pos + 4)
        if not has_needle and b'BAHS' in chunk: has_needle = True
        if not has_ctl and CTL_MAGIC in chunk: has_ctl = True
        for m in NXSH_RE.finditer(chunk):
            if m.end() > cut: nxsh.append(base + m.start())
        tail = chunk[-overlap:] if overlap else b''
        at += len(block)
    if not has_needle and not any(offsets[m] for m in (b'BNSH\0\0\0\0', GLSLC_MAGIC, NEEDLE, SUMO_NX, NVNSH, NSGZ)):
        return None
    return GenericHits(offsets, nxsh, has_ctl, has_mgfx)


def scan_file_in(args):
    import idcl, idtech_res, iga, kpka
    path, rel = args[:2]
    stem, ext = os.path.splitext(path)
    if ext.lower() == '.drp':
        from drp import shader_members

        found = []
        with open(path, 'rb') as f:
            for name, data in shader_members(f, oodle):
                found.extend(glslc_shaders(data, f'/{rel}#{name}'))
        if found:
            return rel, uniq_keys(found), var_pairs(found), {}
    if ext.lower() == '.glslcobj':
        with open(path, 'rb') as f:
            found = glslcobj_shaders(f.read(), '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), {}
    if ext.lower() == '.tiger':
        from tiger import shader_sections
        sections = shader_sections(path, '/' + rel)
        if sections is not None:
            shaders = []
            for where, ctl, code in sections:
                stage = glslc_stage(ctl, code)
                why = check(where, stage, ctl, code) if stage else 'unknown NVN stage'
                if why:
                    red(f'{where}: {why}')
                shaders.append((where, stage, ctl, code))
            return rel, uniq_keys(shaders), set(), {}
    if ext.lower() in ('.zxnb', '.xnz'):
        d = deflated_xnb_effect(path, '/' + rel)
        if d is not None:
            if not d: return rel, {}, set(), {}
            if d[:3] == b'XNB' and d[4] == 5 and d[5] & 0xC0 and len(d) > 14: d = xnb_decompress(d)
            found = mgfx_shaders(d, '/' + rel)
            return rel, uniq_keys(found), var_pairs(found), {}
    with open(path, 'rb') as f:
        head = f.read(16)
        if head[:5] == b'2KPR\x01' and ext.lower() == '.rpkg':
            import rpkg
            return rel, uniq_keys(rpkg.shaders(f, '/' + rel)), set(), {}
        if head[:8] == b'YCD\0\x08\0\0\0' and path.lower().endswith('.pak.yc'):
            from romfs import mmap
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
                found = ycd_shaders(data, '/' + rel)
            return rel, uniq_keys(found), set(), {}
        if head[:8] in iga.MAGICS:
            found = []
            for name, data in iga.shader_members(f, '/' + rel):
                found.extend(glslc_shaders(data, f'/{rel}/{name}'))
            return rel, uniq_keys(found), var_pairs(found), {}
        if head[:4] == b'NXSD':
            f.seek(0)
            found = nxsd_shaders(f.read(), '/' + rel)
            return rel, uniq_keys(found), var_pairs(found), {}
        if head[:4] == b'PARC':
            import parc

            if parc.archive_endian(head) is not None:
                found = []
                for name, offset, data in parc.shader_members(f, head + f.read(16)):
                    found.extend(parc_shaders(data, f'/{rel}/{name}@{offset:#x}'))
                return rel, uniq_keys(found), var_pairs(found), {}
    if head[:8] == BSA105:
        found = bsa_shaders(path, '/' + rel)
        return rel, uniq_keys(found), set(), {}
    if head[:8] == PPKG2:
        found = ppkg_shaders(path, '/' + rel)
        return rel, uniq_keys(found), set(), {}
    if head == BPAK_SHADER:
        found = bpak_shaders(path, '/' + rel)
        return rel, uniq_keys(found), set(), {}
    if ext == '.archive' and head[:8] == b'RDAR\x0c\0\0\0':   # REDengine 4 cooked assets; its Switch 2 GPU programs are kept in the separate RDHS caches.
        return rel, {}, set(), {}
    if (ext == '.bundle' and head[:8] == b'POTATO70'
            or ext == '.cache' and head[:4] in (b'CC3W', b'CS3W')
            or ext == '.w3speech' and head[:4] == b'CSPW'):
        # REDengine 3 cooked assets, collision, sound and speech. The cooked GPU programs live in separate shader caches.
        return rel, {}, set(), {}
    if ext in ('.data', '.patch', '.debug', '.nxpc') and os.path.exists(stem + '.dict'): return rel, {}, set(), {}   # read through its Next Level Games index (nlg_shaders)
    if len(args) <= 2:
        if ext == '.utoc' and head[:16] == b'-==--==--==--==-':   # Unreal IoStore TOC (inline containers are taken by ue_legacy_jobs, shader libraries by decode_ue_shaders)
            return rel, {}, set(), {}
        if ext == '.ucas' and (os.path.exists(stem + '.utoc') or os.path.exists(re.sub(r'_s?\d+$', '', stem) + '.utoc')):   # Unreal IoStore data container (up to 9+ GB; never a loose shader file)
            return rel, {}, set(), {}
        if ext == '.pak':
            with open(path, 'rb') as f:
                try:
                    uepak.footer(f)
                    return rel, {}, set(), {}   # Unreal pak (inline ones are taken by ue_legacy_jobs; archive paks are decoded into ue_shaders)
                except (ValueError, struct.error) as e:
                    # An Unreal pak whose footer the reader does not take (a damaged one, or a layout it does not know) is no other format: unreadable, named in the split's
                    # count of such files, which stops a registered game's build. It was read whole by the generic scan and dropped with no word (GitHub issue #2134)
                    if uepak.magic_in_tail(f): red(f'/{rel}: an Unreal pak whose footer this reader does not read ({e})')
    found = []; trees = {}
    if len(args) > 2 and args[2][0] == EA_ARCHIVE:
        from easf import reader
        found = reader.scan(path, args[2][1], label=rel) or []
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == HALLEY_PACK:
        for name, record in halley_shader_members(path, args[2][1]):
            found.extend(bnsh_shaders(record, 12, f'/{rel}/{name}'))
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == 'diesel':
        try:
            for asset, record in diesel_bundle.shader_members(path, args[2][1]):
                shaders = []
                scan_blob(record, f'/{rel}#{asset}', shaders)
                if not shaders: red(f'{rel}: Diesel shader resource {asset} contains no BNSH programs')
                found.extend(shaders)
        except (OSError, ValueError, zlib.error) as e:
            red(f'{rel}: {e}')
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == TTDAT:
        if args[2][1] is None: red(args[2][2])
        ttdat_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == LIQUID_ARC:
        found = liquid_shaders(path, rel, args[2][1])
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == DATNX:
        if args[2][1] is None: red(args[2][2])
        datnx_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == LSPK:
        if args[2][1] is None: red(args[2][2])
        lspk_shaders(args[2][1], rel, found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == FALCOM_PKA:
        if args[2][1] is None: red(args[2][2])
        falcom_pka_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == SHIFT_PKH:
        if args[2][1] is None: red(args[2][2])
        shift_pkh_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == KIT:   # a range of a KIT archive's members (kit_jobs)
        import kit
        for e in args[2][1]:
            try: d = kit.read(path, e)
            except ValueError as err: red(str(err))
            scan_blob(d, f'/{rel}#{e[0]}', found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == SNOWDROP_TOC:
        snowdrop_sdf_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == b'ARH':
        arh_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == BIGANT_BLOB:
        found = bigant_blob_shaders(path, '/' + rel, *args[2][1:])
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == BNS_DAT:
        bns_dat_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == METALTECH_MT:
        found = metaltech_mt_shaders(args[2][1], '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == NLG_DICT:
        nlg_shaders(path, '/' + rel, found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] in (TTCZ, TTCN):   # a Telltale .ttarch2 (ttarch2_shaders): only its effect pack holds shaders
        with open(path, 'rb') as f: found += ttarch2_shaders(f.read(), '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if path.endswith(('.pkdswitch', '.pkdounce')):   # Double Eleven's resource pack, read through its index (d11_pack_shaders)
        stem, ext = os.path.splitext(path)
        if os.path.exists(stem + ext.replace('.pkd', '.pki', 1)):
            d11_pack_shaders(path, '/' + rel, found)
            return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == UBIART_IPK:   # a UbiArt IPK archive (ipk_shaders): its .fxb effect files, without reading the rest
        ipk_shaders(path, rel, found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == VU_APF:   # a Vector Unit APF package (apf_shaders): every entry decoded and scanned, without reading the package whole
        apf_shaders(path, rel, found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == SIMP_PACKAGE:   # a Thekla package (simp_shaders): its entries decoded and scanned, without reading the package whole
        simp_shaders(path, rel, found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head == KTGL_DATABIN and rel.rsplit('/', 1)[-1] in ('databin', 'patchbin'):
        found = ktgl_databin_shaders(path, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if is_ktgl_lnk(head, ext):
        found = ktgl_lnk_shaders(path, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:8] in (IDRK, PDRK):
        if len(args) > 2 and args[2][0] == IDRK:
            uniq, pairs = idrk_shaders(path, '/' + rel, args[2][1], args[2][2])
        else:
            uniq, pairs = idrk_shaders(path, '/' + rel)
        return rel, uniq, pairs, trees
    if len(args) > 2 and head[:8] == ONEPACK:   # a range of Trinity packs (trpfs_jobs)
        trinity_shaders(path, rel, args[2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and head[:4] == PDAT:   # a byte range of a phx archive (pdat_jobs)
        pdat_shaders(path, rel, args[2][1], args[2][2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and head[:4] in (ZIP, VZIP, OCTANE_ZIP) and args[2][0] == ZIP:   # members of a zip archive (zip_jobs)
        zip_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == VC_ZIP:
        with open(path, 'rb') as f:
            found.extend(visual_concepts.shaders(f, args[2][1], args[2][2], '/' + rel, vc_oodle))
        return rel, uniq_keys(found), set(), trees
    if len(args) > 2 and args[2][0] == UE_LEGACY:   # files of a legacy Unreal pak (ue_legacy_jobs)
        lost = ue_legacy_shaders(path, rel, args[2][1], found, *args[2][2:])
        return rel, uniq_keys(found), var_pairs(found), lost or trees
    if len(args) > 2 and args[2][0] == UE_IO:   # export bundles of an IoStore container beside such a pak (ue_legacy_jobs)
        lost = ue_io_shaders(path, rel, args[2][1], found, *args[2][2:])
        return rel, uniq_keys(found), var_pairs(found), lost or trees
    if len(args) > 2 and args[2][0] == FB_CAS:   # CompiledBytecode resources of a Frostbite cas file (frostbite_jobs)
        frostbite_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == idcl.MAGIC:
        if args[2][1] is None:
            red(args[2][2])
        found = idcl_shaders(path, rel, args[2][1])
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == idtech_res.MAGIC:
        if args[2][1] is None:
            red(args[2][2])
        found = idtech_res_shaders(path, rel, args[2][1])
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == ANVIL_FORGE:   # files of a Ubisoft Anvil / Scimitar forge (forge_jobs)
        if args[2][1] is None: red(args[2][2])
        forge_shaders(path, rel, args[2][1], args[2][2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and head[:4] == RPF6 and args[2][0] == RPF6:   # files of a Rockstar RPF6 archive (rpf_jobs)
        rpf_shaders(path, rel, args[2][1], args[2][2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and head[:4] == PKZL:   # entries of a PlatinumGames PKZ (pkz_jobs)
        pkz_shaders(path, rel, args[2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and head[:4] == CRA:   # files of Camelot's archive (cra_jobs)
        cra_shaders(path, rel, args[2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == CASC:   # files of a CASC archive (casc_jobs)
        casc_shaders(path, rel, args[2][1], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and args[2][0] == D3CPK:   # a byte range of a Diablo III package (d3cpk_jobs)
        d3cpk_shaders(path, rel, args[2][1], args[2][2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and head[:4] == CPK:   # entries of a CRI CPK (cpk_jobs)
        pairs, deferred = cpk_shaders(path, rel, args[2], found, trees if not TREES else dict(TREES))
        extra = DeferredUnity((path, rel, tuple(deferred)), trees) if deferred else trees
        return rel, uniq_keys(found), var_pairs(found) | {(a, b, 'cover') for a, b in pairs}, extra
    if len(args) > 2 and args[2][0] == MDB1:   # .shad entries of a Media.Vision MVGL archive (mvgl_jobs)
        if args[2][1] is None: red(args[2][2])
        pairs = mvgl_shaders(path, rel, args[2][1], args[2][2], found)
        return rel, uniq_keys(found), var_pairs(found) | pairs, trees
    if len(args) > 2 and head[:4] == kpka.KPKA:   # entries of an RE Engine PAK (kpka.jobs)
        kpka.read_shaders(path, rel, args[2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and head[:8] == SMASH_ARC:   # files of Super Smash Bros. Ultimate's data.arc (smash_arc_jobs)
        smash_arc_shaders(path, rel, args[2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2 and head[:4] == b'BDF3':   # entries of a FromSoftware dvdbnd archive (bdt_jobs)
        bdt_shaders(path, rel, args[2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(args) > 2:   # a range of LINKDATA entries (linkdata_jobs)
        linkdata_shaders(path, rel, args[2], found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == b'WAD\x01' and os.path.basename(path) == 'out.wad.nx':   # RAGE WAD variant with split GLSLC arrays (noire_wad_shaders)
        from romfs import mmap
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            found = noire_wad_shaders(d, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == DCX:   # FromSoftware DCX: only .shaderbnd.dcx / .shaderbdlebnd.dcx carry shaders; skip compressed asset/map .dcx files without reading them
        if rel.lower().endswith(('.shaderbnd.dcx', '.shaderbdlebnd.dcx')):
            with open(path, 'rb') as f: dcx_bnd4_shaders(f.read(), '/' + rel, found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == BND2:   # a Criterion Bundle 2 (Need for Speed: Hot Pursuit Remastered's SHADERS.BNDL, Burnout Paradise Remastered's bundles): GLSLC outputs in its zlib resources (bnd2_shaders)
        found += bnd2_shaders(open(path, 'rb').read(), '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == SHARC:   # GIANTS Engine shader archive
        with open(path, 'rb') as f: found = sharc_shaders(f.read(), '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if ext.lower() == '.hvp' and head[:8] == HVP6:
        found = hvp_shaders(path, '/' + rel)
        return rel, uniq_keys(found), set(), trees
    if head[:8] == GODOT_PCK3:
        found = godot_pck_shaders(path, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:3] == b'PAK':   # a Heaps PAK archive (Dead Cells): only its shader cache is read, not its 2 GB of other files (heaps_pak_files, heaps_shaders)
        with open(path, 'rb') as f:
            members = heaps_pak_files(f)
            if members is not None:
                for nm, off, n in members:
                    if nm.endswith('/' + HEAPS_CACHE):
                        f.seek(off); found += heaps_shaders(f.read(n), f'/{rel}{nm}')
                return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == SPKG or head[:4] == b'\0\0\1\0' and path.endswith('.gz'):   # Three Houses' loose shader packages and chunked zlib files (kt_shaders)
        kt_shaders(open(path, 'rb').read(), '/' + rel, found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == b'BMSG' or ue3_package(head, ext):   # an Unreal Engine 3 global shader cache or package (ue3_body, ue3_shaders)
        with open(path, 'rb') as f: d = f.read()
        if d[:4] == UE3_TAG:
            d = ue3_body(d, '/' + rel)
            if os.path.basename(path).startswith('UniShaderBuffer-') and ext == '.upk':
                found += ue3_shared_cache(d, path, rel)
                return rel, uniq_keys(found), var_pairs(found), trees
        found += ue3_shaders(d, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == RFRM:   # a Retro Studios form or pack (rfrm_shaders)
        from romfs import mmap   # mapped, not read: Metroid Prime 4's packs reach 3.9 GB and only their MTRL resources are looked at
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d: found += rfrm_shaders(d, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == VFS2 or (head[:4] == b'VFS3' and not head.startswith(VFS3)):   # Cornfox & Bros. VFS2 archive (vfs2_shaders): indexed GLSLC outputs
        from romfs import mmap
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d: found += vfs2_shaders(d, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head.startswith(VFS3):
        from romfs import mmap
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            for member, body in vfs3_shader_members(d, '/' + rel):
                found.extend(glslc_shaders(body, f'/{rel}{member}'))
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == b'BERG':   # Snowdrop's SDF data slices: shader objects in individual compressed records
        with open(path, 'rb') as f: found += snowdrop_shaders(f.read(), '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == MTARC:   # an MT Framework archive (mtarc_members): its shader package
        mtarc_shaders(open(path, 'rb').read(), '/' + rel, found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == SCNE:   # a Bezel Engine archive (bea_members): each entry scanned as a file of its own (the shaders are BNSH in its .bfsha entries)
        for nm, m in bea_members(open(path, 'rb').read(), '/' + rel): scan_blob(m, f'/{rel}/{nm}', found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:8] == GFPAK:   # a Game Freak archive (gfpak_members): each entry scanned as a file of its own (the shaders are BNSH entries)
        for nm, m in gfpak_members(open(path, 'rb').read(), '/' + rel): scan_blob(m, f'/{rel}{nm}', found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == b'SRYK':
        import vbf
        with open(path, 'rb') as f:
            for entry in vbf.entries(path):
                # Compiled effects and loose GPU programs; texture and sound members carry no shader programs.
                if '.fx' in entry[0] or '/shaders/' in entry[0] or entry[0].endswith(('.vs.bin', '.ps.bin', '.fs.bin')):
                    found += phyre_shaders(vbf.read(f, entry), f'/{rel}/{entry[0]}')
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:8] == DBX:   # DrinkBox's shader container (shaders.dat.nx): one whole-file format, blocks self-checking
        with open(path, 'rb') as f: found += dbx_shaders(f.read(), '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:8] == RENDERDRAGON_MATERIAL:
        with open(path, 'rb') as f: found = renderdragon_nvn_material(f.read(), '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == FZLC:   # REDengine 3's static shader cache (fzlc_shaders)
        found += fzlc_shaders(path, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == b'GDAT' and len(head) >= 12 and struct.unpack_from('<I', head, 8)[0] == 8 + 8 * struct.unpack_from('<I', head, 4)[0]:
        from romfs import mmap
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            found = gdat_shaders(d, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:8] == PAK2 and head[12:16] == bytes(4):   # Super Evil Megacorp PAK2 v1.1 (magic, version 1.1, zero count high word); skips unrelated PAK2 containers such as Cathode's .pak/.pak_switch
        from romfs import mmap
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            found = pak2_shaders(d, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[8:9] == b'\x01' or rel.lower().endswith('.cache'):   # the footer distinguishes the RDHS revisions from each other and from unrelated caches
        with open(path, 'rb') as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - 48))
            tail = f.read()
        if ext == '.cache' and tail[-8:-4] == b'HCXT':   # REDengine 3 texture cache, up to 22 GiB
            return rel, {}, set(), {}
        material = tail[-8:] == RDHS_MATERIAL
        static = tail[-16:-8] == RDHS_STATIC
        if tail[-8:] == RDHS_SWITCH2:
            from romfs import mmap
            with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
                found = rdhs_switch2_shaders(d, '/' + rel)
            return rel, uniq_keys(found), set(), trees
        if material or static:
            if len(tail) < (48 if material else 32): red(f'/{rel}: truncated RDHS footer')
            from romfs import mmap
            with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
                found = rdhs_nvn2_shaders(d, '/' + rel, static=not material)
            return rel, uniq_keys(found), set(), trees
        if tail[-8:-4] == RDHS and (head[8:9] == b'\x01' or os.path.basename(rel) == 'shadernx.cache'):
            found += rdhs_shaders(path, '/' + rel)
            return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == FALCOM_PKA:
        falcom_pka_shaders(path, rel, falcom_pka_index(path, '/' + rel), found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == SHIFT_PKH and path.lower().endswith('.pkh') and os.path.exists(path[:-1]):
        pk_path = path[:-1]
        shift_pkh_shaders(pk_path, rel[:-1], shift_pkh_index(path, pk_path, '/' + rel), found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if len(head) >= 8 and head[:4] == b'\0\0\0\0' and (n := struct.unpack_from('<I', head, 4)[0]):
        size = os.path.getsize(path)
        table_end = 8 + 0x50 * n
        if table_end <= size:
            with open(path, 'rb') as f:
                f.seek(8 + 0x48)
                first_off = struct.unpack('<I', f.read(4))[0]
            if first_off == table_end:
                from romfs import mmap
                with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
                    entries = falcom_pkg(d)
                    if entries is not None:
                        falcom_pkg_shaders(d, entries, '/' + rel, found)
                        return rel, uniq_keys(found), var_pairs(found), trees
    with ExitStack() as stack:
        f = None
        if head[:4] == ZSTD_MAGIC: d = unzs(path)   # by the magic: Paper Mario: The Thousand-Year Door names its zstd files .zst (8,726, its shaders among them)
        else:
            # A large file that no reader takes (e.g., 15.6 GiB NXCX, 8.9 GB RMDP, 11 GB ROM2: GitHub issue #3838) is only searched, so it is mapped and its embedded signatures
            # are scanned in one streaming pass (scan_generic_hits): read whole, it took its size in memory in a worker (OOM on a 16 GB Mac), and multi-pass mmap searches re-read
            # >RAM files from disk for every signature. The header tests below see the same bytes either way, and a file one of them takes by its header is read whole there (whole).
            from romfs import mmap
            f = stack.enter_context(open(path, 'rb'))
            big = f.seek(0, 2) > GENERIC_READ_MAX; f.seek(0)
            if big: d = stack.enter_context(mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ))
            else: d = f.read(); stack.close(); f = None
        if d[:4] in (b'KPKl', b'bKPK'):   # Kaiko / Keen PakFileDevice archive (aPLib-compressed blocks holding BNSH shaders)
            d = whole(d); found = keen_pak_shaders(d, '/' + rel)
            if found: return rel, uniq_keys(found), var_pairs(found), trees
        if d[:4] in (b'SHN!', EMZ, HBH1, CPCK) or d[:8] in (CIVBSF, NNDXDHSC) or (d[:4] == ANVIL_SBIN and d[4:8] == b'\x71\0\0\0'):
            scan_blob(whole(d), '/' + rel, found)
            return rel, uniq_keys(found), var_pairs(found), trees
        if d[:3] == b'\x1f\x8b\x08':   # standard gzip: Skyward Sword HD's Shaders.arc.gz wraps paired GLSLC outputs
            d = ungzip(whole(d), '/' + rel); head = d[:16]   # later format probes inspect decoded bytes, not the gzip timestamp
        if head[4:5] == b'\x78' and path.endswith('.gz') and (z := gust_gz(whole(d))) is not None: d = z; head = d[:16]   # Gust's chunked zlib (gust_gz)
        if head[8:9] == b'\x78' and path.upper().endswith('.ZL_') and (z := ktgl_zl(whole(d))) is not None: d = z; head = d[:16]   # Team Ninja's sized chunked zlib (ktgl_zl)
        if is_shadercache_nx(d):   # BioShock Remastered / BioShock 2 Remastered RomFS shader cache: zlib blocks joined, then NVN records (shadercache_nx)
            d = whole(d); found = shadercache_nx(d, '/' + rel, need=False)
            if found: return rel, uniq_keys(found), var_pairs(found), trees
        # Containers the generic prefilter below would drop, read whole by scan_blob: Monolith's, which it also ships loose, without an ARH/ARD archive (Xenoblade DE;
        # DRSM model streams contain several embedded XBC1 resources; DMPA and DMXM model packages (.wimdo) keep plain HCPS programs beside the model: 18 DMPA files hold the only copy
        # of 14 shaders its Switch 2 Edition's prologue draws with, and DMXM monolib/shader/mirror_ball.wimdo holds 6 shaders at +0xd000), and Phyre's effects and FFX/X-2's loose programs, their two lengths before the code, as Thumper's shader cache has (length_prefixed_code, phyre_shaders)
        if d[:4] in (b'HCPS', b'xbc1', b'DRSM', b'DMPA', b'DMXM', b'RYHP') or d[:8] in (b'cmp\0zlib', DBX) + ADJACENT_NVN_HEADERS or d[8:12] == GFX_MAGIC or length_prefixed_code(d):
            scan_blob(whole(d), '/' + rel, found)
            return rel, uniq_keys(found), var_pairs(found), trees
        if head[:4] != ZSTD_MAGIC and head[4:8] in (ZSTD_MAGIC, LZ4_FRAME_MAGIC): d = unsized(whole(d), '/' + rel)   # HAL's .cmp containers (Kirby and the Forgotten Land: 7,201 of them, 5,121 zstd frames with 19,364 BNSH inside and 2,080 LZ4 frames). Read raw, the split found 121 shaders and the game asked for 900 it did not have ("[RED] shader ... is not in the shader map")
        if d[:4] == b'Yaz0': d = yaz0(whole(d), '/' + rel)
        if d[:3] == b'XNB' and d[4] == 5 and d[5] & 0xC0 and len(d) > 14:   # a compressed XNB (Stardew Valley: 3,535 LZ4 files, 8 LZX): only effects (EffectReader) carry MGFX shaders, and for LZX the reader names sit in the first block, so it decides whether the rest is worth decoding
            d = whole(d)
            if d[5] & 0x80:
                head_d = xnb_decompress(d, first_block=True)
                if b'.EffectReader' not in head_d: return rel, {}, set(), {}
                d = head_d if len(head_d) >= struct.unpack_from('<I', d, 10)[0] else xnb_decompress(d)
            else:
                d = xnb_decompress(d)
        if shaders := sead_prim_nvn1(d, '/' + rel):
            return rel, uniq_keys(shaders), var_pairs(shaders), trees
        if (asset := unity_asset(d)) is not None:
            import unityfs
            try: pairs = unity_shaders(whole(asset), '/' + rel, found, trees if not TREES else dict(TREES))
            except unityfs.NoTree: return rel, {}, set(), DeferredUnity(args, trees)
            return rel, uniq_keys(found), var_pairs(found) | {(a, b, 'cover') for a, b in pairs}, trees
        # a SARC may hold Yaz0 or zstd members, or control sections in members no test above names (Tears of the Kingdom Switch 2 Edition's Rouleau archive: an NDSR pack and a bare roulibr network file, the movie's 13 shaders); a NARC packed ones (cra.undo)
        container = (d[:4] in (b'MSHD', b'NDSR', b'NDVE', b'ROUL') or d[:4] == b'NARC' and b'\xfe\xff'.startswith(d[4:6]) or roulibr_table(d) or nvn_loose_spans(d)
                     or d[:4] == b'SARC' and (b'Yaz0' in d or ZSTD_MAGIC in d or CTL_MAGIC in d) or bytes(d[:8]) in PACX4_ROOTS or d[:8] in (PACX402, SUMO_MUX) or d[:12] == ANVIL_CODE)
        hits = None
        if container: d = whole(d)
        elif not isinstance(d, bytes):
            assert f is not None
            hits = scan_generic_hits(f)
            if hits is None: return rel, {}, set(), {}
        elif not any(n in d for n in GENERIC_NEEDLES): return rel, {}, set(), {}
        if hits is None: scan_blob(d, '/' + rel, found)
        else: scan_blob(d, '/' + rel, found, hits=hits)
        # whole GLSLC outputs in a file no other reader takes (FINAL FANTASY TACTICS - The Ivalice Chronicles: its engine's technique files, resources_nx/…/shader/*.tec, 261 outputs beside
        # main's 49). Metroid Dread's MSHD files hold GLSLC outputs too, which mshd_shaders already reads; no other profile's loose files hold any
        if not found and d[:4] != b'MSHD' and (GLSLC_MAGIC in d if hits is None else hits.offsets[GLSLC_MAGIC]):
            found += glslc_shaders(d, '/' + rel, need=False) if hits is None else glslc_shaders(d, '/' + rel, need=False, offsets=hits.offsets[GLSLC_MAGIC])
        return rel, uniq_keys(found), var_pairs(found), trees

def read_registered_sources(path: str) -> dict[tuple[str, str], str]:
    if not path: return {}
    sources = {}
    try:
        with open(path, encoding='utf-8') as table:
            for line in table:
                fields = line.rstrip('\n').split('\t', 4)
                if len(fields) == 5:
                    _, _, stage, key, source = fields
                    sources[key, stage] = source
    except FileNotFoundError: pass   # the packer checks that registered tables exist
    return sources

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

def glslc_play(manifest):
    """Read whole outputs of the existing host capture. Keep pairs within each file even when just one of their stages needs a new map row."""
    with open(manifest, encoding='utf-8') as f: paths = json.load(f)
    played, pairs = [], set()
    for path in paths:
        label = f'/glslc_play/{os.path.basename(path)}'
        try:
            with open(path, 'rb') as f: data = f.read()
            whole = data.startswith(GLSLC_MAGIC) and glslc_layout(data, 0)[0] == len(data)
            found = glslc_shaders(data, label, need=False, offsets=(0,)) if whole else []
        except (OSError, struct.error) as e:
            print(f'[RED] {path}: could not read GLSLC capture: {e}', flush=True)
            continue
        if not found:
            print(f'[RED] {path}: no complete GLSLC shader output', flush=True)
            continue
        played.extend(found)
        pairs.update(var_pairs(found))
    return uniq_keys(played), pairs

def nso_image(path):   # an NSO's image (dm/tools/nso.py); nso.Error (a ValueError) on a damaged file
    import nso
    with open(path, 'rb') as f: return bytes(nso.load(f.read(), path).image)

def spelunky_shaders(img, label):
    from spelunky_assets import shader_members
    found = []
    try:
        for path, data in shader_members(img):
            where = f'{label}#{path}'
            code_size, = field(data, '<I', 0, where)
            stored_ctl, = field(data, '<I', 4 + code_size, where)
            code = span(data, 4, code_size, where)
            ctl = span(data, 8 + code_size, stored_ctl, where)
            size, = field(ctl, '<I', 0x20, where)
            if len(data) != 8 + code_size + stored_ctl or size > stored_ctl:
                red(f'{where}: shader lengths do not fit the member')
            # Some pixel members append reflection after the control bytes the NVN key uses.
            ctl = ctl[:size]
            stage = glslc_stage(ctl, code)
            if stage not in ('vs', 'ps'):
                red(f'{where}: invalid shader stage')
            if why := check(where, stage, ctl, code):
                red(f'{where}: {why}')
            found.append((where, stage, ctl, code))
    except ValueError as error:
        red(f'{label}: {error}')
    return found


HAXE_B64_DEC = {c: i for i, c in enumerate(b'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789%:')}
KHA_SHADER_MAGIC = b'ADQSdp'   # bytes 3..7 of {u32 ctl_len (< 16 MiB), CTL_MAGIC 34 12 76 98} in Haxe base64
KHA_SHADER_RE = re.compile(rb's(\d{3,7}):([A-Za-z0-9%:]{4}ADQSdp[A-Za-z0-9%:]+)')


def haxe_b64_decode(data):
    """Decode Haxe Unserializer's base64 byte alphabet (A-Za-z0-9%:, unpadded)."""
    out = bytearray()
    n = len(data)
    i = 0
    while i + 3 < n:
        a, b, c, d = HAXE_B64_DEC[data[i]], HAXE_B64_DEC[data[i + 1]], HAXE_B64_DEC[data[i + 2]], HAXE_B64_DEC[data[i + 3]]
        out.append((a << 2) | (b >> 4))
        out.append(((b & 15) << 4) | (c >> 2))
        out.append(((c & 3) << 6) | d)
        i += 4
    rem = n - i
    if rem == 2:
        out.append((HAXE_B64_DEC[data[i]] << 2) | (HAXE_B64_DEC[data[i + 1]] >> 4))
    elif rem == 3:
        a, b, c = HAXE_B64_DEC[data[i]], HAXE_B64_DEC[data[i + 1]], HAXE_B64_DEC[data[i + 2]]
        out.append((a << 2) | (b >> 4))
        out.append(((b & 15) << 4) | (c >> 2))
    elif rem == 1:
        raise ValueError('truncated Haxe base64 payload')
    return bytes(out)


def kha_shaders(img, label):
    """Kha / Kinc Switch NVN shaders embedded in main as Haxe Unserializer Bytes strings (s<len>:<haxe-base64>).
    Each decoded blob is {u32 control_len, control, u32 code_len, code, reflection table} (kinc_g4_shader_init)."""
    found = []
    for m in KHA_SHADER_RE.finditer(img):
        slen = int(m.group(1))
        body = m.group(2)
        if len(body) < slen:
            continue
        where = f'{label}#KHA@{m.start():#x}'
        try:
            raw = haxe_b64_decode(body[:slen])
        except ValueError as error:
            red(f'{where}: {error}')
        if len(raw) < 0x768 or raw[4:8] != CTL_MAGIC:
            continue
        ctl_size, = field(raw, '<I', 0, where)
        ctl = span(raw, 4, ctl_size, where)
        code_size, = field(raw, '<I', 4 + ctl_size, where)
        code = span(raw, 8 + ctl_size, code_size, where)
        stored_ctl, = field(ctl, '<I', 0x20, where)
        if stored_ctl > ctl_size:
            red(f'{where}: control length {stored_ctl:#x} exceeds {ctl_size:#x}')
        ctl = ctl[:stored_ctl]
        stage = glslc_stage(ctl, code)
        if not stage:
            red(f'{where}: invalid shader stage')
        if why := check(where, stage, ctl, code):
            red(f'{where}: {why}')
        found.append((where, stage, ctl, code))
    return found


def aplib_decompress(src, max_out):
    """Decompress one aPLib block (aP_depack; used by Kaiko / Keen PakFileDevice, e.g. Darksiders Warmastered Edition main+0xeb5e20)."""
    if not src or max_out <= 0:
        raise ValueError('empty aPLib block')
    n = len(src)
    out = bytearray()
    pos = 1
    out.append(src[0])
    tag = 0
    bitcount = 0

    def getbit():
        nonlocal pos, tag, bitcount
        if bitcount == 0:
            if pos >= n:
                raise ValueError('truncated aPLib bitstream')
            tag = src[pos]; pos += 1
            bitcount = 8
        bit = (tag >> 7) & 1
        tag = (tag << 1) & 0xff
        bitcount -= 1
        return bit

    def getgamma():
        res = 1
        while True:
            res = (res << 1) | getbit()
            if res > 0x1000000:
                raise ValueError('overflow in aPLib gamma code')
            if not getbit():
                return res

    lwm = 0
    r0 = 0
    while True:
        if getbit():
            if getbit():
                if getbit():
                    offs = 0
                    for _ in range(4):
                        offs = (offs << 1) | getbit()
                    if len(out) >= max_out:
                        raise ValueError('aPLib block exceeds expected size')
                    if offs:
                        if offs > len(out):
                            raise ValueError(f'aPLib 4-bit offset {offs} exceeds output {len(out)}')
                        out.append(out[-offs])
                    else:
                        out.append(0)
                    lwm = 0
                else:
                    if pos >= n:
                        raise ValueError('truncated aPLib short match')
                    b = src[pos]; pos += 1
                    offs = b >> 1
                    if offs == 0:
                        break
                    length = 2 + (b & 1)
                    if offs > len(out):
                        raise ValueError(f'aPLib short offset {offs} exceeds output {len(out)}')
                    if len(out) + length > max_out:
                        raise ValueError('aPLib block exceeds expected size')
                    for _ in range(length):
                        out.append(out[-offs])
                    r0 = offs
                    lwm = 1
            else:
                offs = getgamma()
                if lwm == 0 and offs == 2:
                    length = getgamma()
                    if r0 == 0 or r0 > len(out):
                        raise ValueError(f'aPLib repeat offset {r0} invalid at output {len(out)}')
                    if len(out) + length > max_out:
                        raise ValueError('aPLib block exceeds expected size')
                    for _ in range(length):
                        out.append(out[-r0])
                else:
                    offs -= 3 if lwm == 0 else 2
                    if pos >= n:
                        raise ValueError('truncated aPLib match offset')
                    offs = (offs << 8) | src[pos]; pos += 1
                    length = getgamma()
                    if offs >= 32000: length += 1
                    if offs >= 1280: length += 1
                    if offs < 128: length += 2
                    if offs == 0 or offs > len(out):
                        raise ValueError(f'aPLib offset {offs} invalid at output {len(out)}')
                    if len(out) + length > max_out:
                        raise ValueError('aPLib block exceeds expected size')
                    for _ in range(length):
                        out.append(out[-offs])
                    r0 = offs
                lwm = 1
        else:
            if pos >= n:
                raise ValueError('truncated aPLib literal')
            if len(out) >= max_out:
                raise ValueError('aPLib block exceeds expected size')
            out.append(src[pos]); pos += 1
            lwm = 0
    return bytes(out)


def keen_pak_shaders(d, label):
    """Kaiko / Keen PakFileDevice compressed archives ('KPKl' little-endian or 'bKPK' big-endian) embedded in main or RomFS.
    Header: {4s magic, u32 flags, u32 align, u32 chunk_size, u64 dir_off, u64 reserved}; directory at dir_off: {u32 count,
    count * {u32 hash, u32 off_units}}; each entry at off_units * align: {u32 uncomp_size, u32 nblk, u32 comp_size[nblk],
    aPLib blocks (or raw bytes when nblk == 0)}. Darksiders Warmastered Edition embeds its 77 built-in engine BNSH shaders
    (Scaleform, FXAA, bloom, video, post-processing) in main's /linkedresourcespakfile KPKl archive."""
    found = []
    n = len(d)
    for magic, order in ((b'KPKl', '<'), (b'bKPK', '>')):
        pos = 0
        while True:
            base = d.find(magic, pos)
            if base < 0:
                break
            pos = base + 4
            if base + 0x20 > n:
                continue
            flags, align, chunk_sz, dir_off = struct.unpack_from(order + 'IIIQ', d, base + 4)
            if flags != 0 or align == 0 or align > 0x10000 or (align & (align - 1)) != 0:
                continue
            if not (0x100 <= chunk_sz <= 0x1000000) or not (0x20 <= dir_off <= n - base - 4):
                continue
            count, = struct.unpack_from(order + 'I', d, base + dir_off)
            if count == 0 or count > 0x100000 or dir_off + 4 + count * 8 > n - base:
                continue
            entries = [struct.unpack_from(order + 'II', d, base + dir_off + 4 + i * 8)[1] * align for i in range(count)]
            if any(not (0x20 <= off <= dir_off - 8) for off in entries):
                continue
            for i, rel_off in enumerate(entries):
                off = base + rel_off
                uncomp_sz, nblk = struct.unpack_from(order + 'II', d, off)
                where = f'{label}#KPK@{base:#x}#{i}'
                if nblk == 0:
                    if rel_off + 8 + uncomp_sz <= dir_off:
                        raw = d[off + 8:off + 8 + uncomp_sz]
                    elif uncomp_sz >= 8 and rel_off + uncomp_sz == dir_off:
                        # Keen KPKl's trailing filename table stores its own 8-byte header inside its size word
                        raw = d[off + 8:base + dir_off]
                    else:
                        red(f'{where}: raw entry exceeds KPK directory')
                else:
                    hdr_end = rel_off + 8 + nblk * 4
                    if hdr_end > dir_off or uncomp_sz > nblk * chunk_sz:
                        red(f'{where}: invalid KPK block table ({nblk} blocks for {uncomp_sz} bytes)')
                    blk_sizes = struct.unpack_from(order + f'{nblk}I', d, off + 8)
                    p = base + hdr_end
                    if hdr_end + sum(blk_sizes) > dir_off:
                        red(f'{where}: KPK block payloads exceed directory')
                    chunks = []
                    rem = uncomp_sz
                    for bsz in blk_sizes:
                        want = min(chunk_sz, rem)
                        try:
                            dec = aplib_decompress(d[p:p + bsz], want)
                        except ValueError as e:
                            red(f'{where}: {e}')
                        chunks.append(dec)
                        rem -= len(dec)
                        p += bsz
                    raw = b''.join(chunks)
                    if len(raw) != uncomp_sz:
                        red(f'{where}: decoded {len(raw)} bytes, expected {uncomp_sz}')
                scan_blob(raw, where, found)
            pos = base + dir_off + 4 + count * 8
    return found


def scan_batch(jobs):   # scan_file over a batch of jobs, in a pool worker
    return [scan_file(j) for j in jobs]


def pooled(ex, jobs, total, start=0, chunk=1):
    """scan_file over jobs in the pool, the results in job order, with a 'progress: <done>/<total>' line at most twice a second (the NSP script shows it as
    the stage's count). The count is of the jobs finished in any order: counted in order it would stall behind one slow archive range while the others finish.
    A batch that failed is not counted. A worker that dies (macOS kills a process that runs the Mac out of memory) fails every batch not finished with
    BrokenProcessPool: counted, they showed every job done ('progress: 535/535') and the traceback named no file (GitHub issue #3946). The batches that were
    running or next in line are the first unfinished ones in submission order, as the pool hands them out: a red line names their unique files, largest first"""
    batches = [jobs[i:i + chunk] for i in range(0, len(jobs), chunk)]
    futures, broken = {}, None
    for b in batches:
        try: futures[ex.submit(scan_batch, b)] = b
        except cf.BrokenExecutor as e: broken = e; break
    done, pending, shown = start, set(futures), 0.0
    while pending:
        finished, pending = cf.wait(pending, timeout=0.5)
        done += sum(len(futures[f]) for f in finished if not f.cancelled() and f.exception() is None)
        if not pending or time.monotonic() - shown >= 0.5: print(f'progress: {done}/{total}', flush=True); shown = time.monotonic()
    lost = [b for f, b in futures.items() if not f.cancelled() and isinstance(f.exception(), cf.BrokenExecutor)]
    if lost: print(f'[RED] {lost_files(lost[:getattr(ex, "_max_workers", 1) + 1])}', flush=True)
    res = [r for f in futures for r in f.result()]
    if broken is not None: raise broken
    return res


def lost_files(batches, most=8):
    """The red line for a pool that broke: the unique files of the batches a dead worker could have held, largest first with their sizes (a job is (path, relative path, …))"""
    by_rel = {}
    for b in batches:
        for job in b:
            path, rel = (job[0], job[1]) if isinstance(job, tuple) and len(job) > 1 else (None, str(job))
            if rel in by_rel: continue
            try: size = os.path.getsize(path) if isinstance(path, str) else -1
            except OSError: size = -1
            by_rel[rel] = size
    sized = sorted(by_rel.items(), key=lambda x: -x[1])
    names = ', '.join(f'{rel} ({size / 2**20:.1f} MB)' if size >= 0 else rel for rel, size in sized[:most])
    more = f' and {len(sized) - most} more' if len(sized) > most else ''
    subject = names if len(sized) == 1 else f'one of these {len(sized)} files: {names}{more}'
    tail = '' if len(sized) == 1 else ', and the largest file here is the likeliest one'
    return (f'a worker of the split pool ended abruptly while scanning {subject}. macOS kills a process that runs the Mac '
            f"out of memory (Console's crash or jetsam report for the Python process says so){tail}")


def file_heads(paths):   # the five archive finders share one read per path
    heads = []
    for path in paths:
        with open(path, 'rb', buffering=0) as f: heads.append(f.read(8))
    return heads


def diesel_jobs(files):
    labels = dict(files)
    jobs, packs = [], set()
    for db, rel in files:
        if os.path.basename(db) != 'bundle_db.blb': continue
        directory = os.path.dirname(db)
        streams = [p[:-4] for p in labels if p.endswith('.bfs') and os.path.dirname(p) == directory and p[:-4] + '_h.bundle' in labels]
        if not streams: continue
        try:
            ids = diesel_bundle.shader_ids(db)
            found = set()
            for base in streams:
                for pack, ranges in diesel_bundle.packs(base, ids):
                    packs.add(pack)
                    if ranges:
                        jobs.append((pack, labels[pack], ('diesel', ranges)))
                        found.update(asset for asset, _, _ in ranges)
            if missing := ids - found: red(f'{rel}: missing Diesel shader resource(s) {sorted(missing)}')
        except (OSError, ValueError, struct.error, zlib.error) as e:
            red(f'{rel}: {e}')
    return jobs, packs


BIGANT_BLOB = b'BLOB'
BIGANT_SHADERS_HASH = 0xe45e4095ee55f1e2   # lowercase FNV-1a 64-bit hash of "shaders.blob" (Cricket 24 main 0xb92c0)


def bigant_unchunk(buf, expect, where):
    """Big Ant blob stream: stored raw or a sequence of [u32 chunk_size (including the 4-byte prefix)][zstd frame] chunks."""
    if len(buf) == expect and not (len(buf) >= 8 and buf[4:8] == ZSTD_MAGIC):
        return bytes(buf)
    pos, out, zstd = 0, bytearray(), zstd_mod()
    while pos < len(buf):
        csz = field(buf, '<I', pos, where)[0]
        if csz < 8 or pos + csz > len(buf) or buf[pos + 4:pos + 8] != ZSTD_MAGIC:
            red(f'{where}: invalid chunked zstd frame at {pos:#x} (size {csz:#x})')
        try:
            out.extend(zstd.decompress(buf[pos + 4:pos + csz]))
        except Exception as e:
            red(f'{where}: chunked zstd decode failed at {pos:#x}: {e}')
        pos += csz
    if len(out) != expect:
        red(f'{where}: decompressed {len(out):#x} bytes, blobset expects {expect:#x}')
    return bytes(out)


def bigant_blob_shaders(path, label, main_comp, main_decomp, vram_comp, vram_decomp):
    """Big Ant Studios shaders.blob (Cricket 24): two chunked-zstd streams (CPU metadata + NVN control sections, then GPU code pool).
    Header +0x28 / +0x2c hold signed self-relative offsets to the graphics and compute program tables (u32 count, then 0x80-byte entries)."""
    with open(path, 'rb') as f:
        raw = f.read()
    if len(raw) != main_comp + vram_comp:
        red(f'{label}: size {len(raw):#x} does not match blobset main {main_comp:#x} + vram {vram_comp:#x}')
    main_d = bigant_unchunk(raw[:main_comp], main_decomp, f'{label} main')
    vram_d = bigant_unchunk(raw[main_comp:], vram_decomp, f'{label} vram')
    out = []

    def read_stage(where, code_off, ctl_at, expect_cs=False):
        ctl_head = span(main_d, ctl_at, 0x24, where)
        ctl = span(main_d, ctl_at, ctl_len(ctl_head), where)
        ncode = field(ctl, '<I', 0x704, where)[0]
        code = span(vram_d, code_off, ncode, where)
        st = 'cs' if expect_cs else sph_stage(code)
        if not st:
            red(f'{where}: unknown shader stage')
        why = check(where, st, ctl, code)
        if why:
            red(f'{where}: {why}')
        return st, bytes(ctl), bytes(code)

    g_rel = field(main_d, '<i', 0x28, label)[0]
    g_at = 0x28 + g_rel
    g_count = field(main_d, '<I', g_at, f'{label} gfx table')[0]
    for i in range(g_count):
        ent = g_at + 4 + i * 0x80
        nst = field(main_d, '<I', ent, f'{label} gfx[{i}]')[0]
        if nst > 5:
            red(f'{label} gfx[{i}]: invalid stage count {nst}')
        for s in range(nst):
            where = f'{label} gfx[{i}].{s}'
            code_off, ctl_rel = field(main_d, '<Ii', ent + 4 + s * 8, where)
            st, ctl, code = read_stage(where, code_off, ent + 8 + s * 8 + ctl_rel)
            out.append((f'{label}#var{i}', st, ctl, code))

    c_rel = field(main_d, '<i', 0x2c, label)[0]
    c_at = 0x2c + c_rel
    c_count = field(main_d, '<I', c_at, f'{label} cs table')[0]
    for i in range(c_count):
        ent = c_at + 4 + i * 0x80
        where = f'{label} cs[{i}]'
        code_off, ctl_rel = field(main_d, '<Ii', ent, where)
        st, ctl, code = read_stage(where, code_off, ent + 4 + ctl_rel, expect_cs=True)
        out.append((f'{label}#cs{i}', st, ctl, code))
    return out


def bigant_blobset_jobs(files, heads):
    """Big Ant Studios BLOB index (data-0.blobset.nx): claims its hashed data/<hh>/<14hex> members and schedules shaders.blob only."""
    jobs, claimed = [], set()
    by_path = dict(files)
    for p, rel in files:
        if heads[p][:4] != BIGANT_BLOB or len(heads[p]) < 8:
            continue
        count = struct.unpack_from('<I', heads[p], 4)[0]
        if not count or os.path.getsize(p) != 8 + 24 * count:
            continue
        with open(p, 'rb') as f:
            data = f.read()
        hashes = struct.unpack_from(f'<{count}Q', data, 8)
        hash_set = set(hashes)
        base_dir = os.path.dirname(p)
        prefix = base_dir + '/' if base_dir else ''
        claimed.add(p)
        for fp, _ in files:
            if not fp.startswith(prefix):
                continue
            sub = fp[len(prefix):]
            if len(sub) == 17 and sub[2] == '/':
                try:
                    h = int(sub[:2] + sub[3:], 16)
                except ValueError:
                    continue
                if h in hash_set:
                    claimed.add(fp)
        if BIGANT_SHADERS_HASH in hash_set:
            idx = hashes.index(BIGANT_SHADERS_HASH)
            sizes = struct.unpack_from('<4I', data, 8 + 8 * count + 16 * idx)
            sp = os.path.join(base_dir, f'{BIGANT_SHADERS_HASH >> 56:02x}', f'{BIGANT_SHADERS_HASH & ((1 << 56) - 1):014x}')
            if sp not in by_path:
                red(f'{rel}: blobset lists shaders.blob ({sp}) but file is missing')
            jobs.append((sp, by_path[sp], (BIGANT_BLOB, *sizes)))
    return jobs, claimed


BNS_DAT = b'BNS_DAT'


def bns_dat_shaders(path, rel, ents, out):
    """Bandai Namco sector-aligned .DAT archive (GO VACATION's DISC.DAT, RIZ/RIZ.DAT, SHD/SHD.DAT):
    each entry is either raw sectors (ctype 0) or a zlib stream right-aligned to its 2048-byte sector span (ctype 2)."""
    with open(path, 'rb') as f:
        for name, byte_off, read_len, ctype, usz in ents:
            where = f'/{rel}#{name}' if name else f'/{rel}@0x{byte_off:x}'
            f.seek(byte_off)
            raw = f.read(read_len)
            if len(raw) != read_len:
                red(f'{where}: truncated archive entry ({len(raw)} of {read_len} bytes)')
            if ctype == 2:
                try:
                    data = zlib.decompress(raw)
                except zlib.error as e:
                    red(f'{where}: zlib decompression failed: {e}')
                if usz and len(data) != usz:
                    red(f'{where}: decompressed size {len(data):#x} does not match table {usz:#x}')
            else:
                data = raw
            if any(m in data for m in (b'BNSH\0\0\0\0', b'SARC', b'FSHA', GLSLC_MAGIC)):
                scan_blob(data, where, out)


def _bns_dat_name(img, nptr):
    if nptr == 0:
        return ''
    if not (0x1000 <= nptr < len(img)):
        return None
    end = img.find(b'\0', nptr, min(len(img), nptr + 128))
    if end <= nptr:
        return None
    raw = img[nptr:end]
    if any(b < 0x20 or b > 0x7e for b in raw):
        return None
    return raw.decode('ascii')


def _bns_dat_ent(img, o, max_sec):
    if o < 0 or o + 0x28 > len(img):
        return None
    sec, nsec, _flg, ctype, csz, usz, z, nptr = struct.unpack_from('<IIIIIIQQ', img, o)
    if z != 0 or ctype not in (0, 2) or sec + nsec > max_sec:
        return None
    if ctype == 2:
        if not (0 < csz <= nsec * 0x800 and usz >= csz):
            return None
    elif csz != 0 or usz != 0:
        return None
    name = _bns_dat_name(img, nptr)
    if name is None:
        return None
    return (sec, nsec, ctype, csz, usz, name)


def bns_dat_jobs(files, mains, parts=32):
    """Discover 40-byte Bandai Namco sector tables in main matching 2048-byte-aligned RomFS .DAT archives:
    {u32 sector, u32 sectors, u32 flags, u32 ctype (0 raw / 2 right-aligned zlib), u32 comp_size, u32 uncomp_size, u64 zero, u64 name_ptr}."""
    cands = []
    for p, r in files:
        if not r.upper().endswith('.DAT'):
            continue
        sz = os.path.getsize(p)
        if sz >= 0x10000 and (sz & 0x7ff) == 0:
            cands.append((p, r, sz, r.rsplit('/', 1)[-1].encode('ascii', 'ignore')))
    if not cands or not mains:
        return [], set()

    matched = {}
    for main_path in mains:
        img = nso_image(main_path)
        active = [(p, r, sz) for p, r, sz, base in cands if p not in matched and base and base in img]
        if not active:
            continue
        max_sec_all = max(sz for _, _, sz in active) // 0x800

        seen_ranges = []
        for match in re.finditer(b'\x02\x00\x00\x00', img):
            o = match.start() - 0x0c
            if o < 0 or (o & 3) or any(lo <= o < hi for lo, hi in seen_ranges):
                continue
            e = _bns_dat_ent(img, o, max_sec_all)
            if e is None or not e[5]:
                continue
            before = []
            lo = o
            while (pe := _bns_dat_ent(img, lo - 0x28, max_sec_all)) is not None and pe[5]:
                before.append(pe)
                lo -= 0x28
            ents = list(reversed(before))
            ents.append(e)
            hi = o + 0x28
            while (ne := _bns_dat_ent(img, hi, max_sec_all)) is not None:
                ents.append(ne)
                hi += 0x28
                if not ne[5]:
                    break
            seen_ranges.append((lo, hi))
            if len(ents) < 2:
                continue
            end_bytes = max((x[0] + x[1]) * 0x800 for x in ents)
            z0 = next((x for x in ents if x[2] == 2), None)
            if z0 is None:
                continue
            for p, r, sz in active:
                if p in matched or end_bytes != sz:
                    continue
                boff = z0[0] * 0x800 + (z0[1] * 0x800 - z0[3])
                with open(p, 'rb') as f:
                    f.seek(boff)
                    hdr = f.read(2)
                if len(hdr) == 2 and hdr[0] == 0x78 and ((hdr[0] << 8) | hdr[1]) % 31 == 0:
                    rows = []
                    for sec, nsec, ctype, csz, usz, name in ents:
                        if ctype == 2:
                            rows.append((name, sec * 0x800 + (nsec * 0x800 - csz), csz, 2, usz))
                        elif nsec > 0:
                            rows.append((name, sec * 0x800, nsec * 0x800, 0, nsec * 0x800))
                    matched[p] = (r, rows)
                    break

    if not matched:
        return [], set()
    jobs = []
    step = max(1, sum(e[2] for _, rows in matched.values() for e in rows) / parts)
    for p, (r, rows) in matched.items():
        cur, size = [], 0
        for e in rows:
            cur.append(e)
            size += e[2]
            if size >= step:
                jobs.append((p, r, (BNS_DAT, tuple(cur))))
                cur, size = [], 0
        if cur:
            jobs.append((p, r, (BNS_DAT, tuple(cur))))
    return jobs, set(matched)


METALTECH_MT = b'MT_IDX'


def metaltech_mt_index(data):
    """Parse a Metalhead .mt.index file: back-to-back u8 length + ASCII .mt chunk filename."""
    pos, n, names = 0, len(data), []
    if not n:
        return None
    while pos < n:
        ln = data[pos]
        pos += 1
        if not ln or pos + ln > n:
            return None
        try:
            name = data[pos:pos + ln].decode('ascii')
        except UnicodeDecodeError:
            return None
        if '/' in name or '\\' in name or not name.endswith('.mt'):
            return None
        names.append(name)
        pos += ln
    return names


def metaltech_mt_shaders(parts, label):
    """Join a Metalhead .mt.index's raw-deflate chunks (or a standalone .mt) and extract PhyreEngine NVN shaders."""
    chunks = []
    for part in parts:
        with open(part, 'rb') as f:
            chunks.append(f.read())
    raw = b''.join(chunks)
    if not raw:
        return []
    if raw[:4] == b'RYHP':
        data = raw
    else:
        try:
            data = zlib.decompress(raw, -15)
        except zlib.error as e:
            red(f'{label}: raw deflate failed: {e}')
    return phyre_cluster_shaders(data, label)


def metaltech_mt_jobs(files):
    """Metalhead PhyreEngine .mt / .mt.index archives (Super Mega Baseball 3): join chunked raw-deflate .mt streams listed by each .mt.index and decode standalone .mt files."""
    jobs, claimed = [], set()
    by_path = dict(files)
    for p, rel in files:
        if not rel.endswith('.mt.index'):
            continue
        with open(p, 'rb') as f:
            names = metaltech_mt_index(f.read())
        if not names:
            continue
        base_dir = os.path.dirname(p)
        parts = []
        for nm in names:
            cp = os.path.join(base_dir, nm)
            if cp not in by_path:
                red(f'{rel}: index lists missing chunk {nm}')
            parts.append(cp)
            claimed.add(cp)
        claimed.add(p)
        jobs.append((p, rel, (METALTECH_MT, tuple(parts))))
    if jobs:
        for p, rel in files:
            if rel.endswith('.mt') and p not in claimed:
                claimed.add(p)
                if os.path.getsize(p) > 0:
                    jobs.append((p, rel, (METALTECH_MT, (p,))))
    return jobs, claimed


def plan_jobs(files, heads, romfs_v, main_v):
    import idcl, kpka
    liquid = [(p, r, (LIQUID_ARC, n)) for p, r in files if heads[p][:3] == LIQUID_ARC and (n := liquid_index(p)) is not None]
    liquid_files = {p[:-4] + ext for p, _, _ in liquid for ext in ('.idx', '.str', '.dat')}
    vc_work, vc_stores = vc_jobs(files, heads)
    idcl_files = [(p, r) for p, r in files if heads[p] in idcl.MAGICS]
    res_jobs, res_archives = idtech_res_jobs(files, heads)
    files = [(p, r) for p, r in files if p not in vc_stores and p not in liquid_files and p not in res_archives and heads[p] not in idcl.MAGICS]
    def starting(*magics): return [(p, r) for p, r in files if heads[p][:4] in magics]

    big = liquid + res_jobs + [j for p, r in files for j in (linkdata_jobs(p, r) or [])]   # Three Houses' 6.9 GB DATA1.bin: one job per range of entries, not one read of the whole file
    halley, halley_paths = version_archive_jobs(((p, r) for p, r in files if heads[p] == HALLEY_PACK), romfs_v, main_v, HALLEY_PACK)
    big += halley
    if halley_paths:
        files = [(p, r) for p, r in files if p not in halley_paths]
    pak_jobs, paks = kpka.jobs(files)   # Monster Hunter Rise's PAKs: the newest copy of each path, in ranges of entries
    tr_jobs, trp = trpfs_jobs(files)   # Pokémon Legends: Z-A's Trinity packs (data.trpfs and its index data.trpfd), decoded by the game's own Oodle in the Mac host
    ue_jobs, uep = ue_legacy_jobs(files, mains=main_v)   # Unreal paks with inline shaders: DRAGON QUEST XI S's legacy ones (the game's own LZ5 in the Mac host), OCTOPATH TRAVELER II's (Zlib)
    bd_jobs, bdts = bdt_jobs(files)   # Dark Souls Remastered's dvdbnd archives: the entries of each .bdt by its .bhd5 index, in ranges
    arc_jobs, arcs = smash_arc_jobs(files)   # Super Smash Bros. Ultimate's data.arc: its current files, in ranges
    pz_jobs, pkzs = pkz_jobs(files)   # Bayonetta 3's PKZ archives, Oodle Kraken decoded by the game's own decoder in the Mac host
    ck_jobs, cpks = cpk_jobs(files)   # Bayonetta 2's CRI CPK archives (CRILAYLA entries)
    mv_jobs, mvgls = mvgl_jobs(starting(MDB1))   # Media.Vision's MVGL archives (Digimon Story Time Stranger's wide MDB1; Cyber Sleuth's legacy MDB1)
    d3_jobs, d3s = d3cpk_jobs(files)   # Diablo III's packages (zlib streams, d3cpk.py)
    ca_jobs, cascs = casc_jobs(files)   # Diablo II: Resurrected's CASC archives (casc.py)
    cr_jobs, cras = cra_jobs(starting(CRA))   # Mario Tennis Fever's CRA archive, its index in the NRO the game decodes at run time
    zp_jobs, zips = zip_jobs(starting(ZIP, VZIP, OCTANE_ZIP))   # Portal's game.zip, Star Fox's VZIP, Avalanche Octane's indexed zips
    ah_jobs, arhs = arh_jobs(files)   # Monolith's ARH1/ARH2 indexes and embedded XBC1/HCPS programs
    fb_jobs, fbs = frostbite_jobs(files)   # EA SPORTS FC 27's Frostbite bundles, Oodle Leviathan decoded by the game's own decoder in the Mac host
    fg_jobs, forges = forge_jobs(files)   # Ubisoft Anvil / Scimitar forges (Immortals Fenyx Rising v28, The Ezio Collection v25/v31), Oodle decoded by the game's own decoder in the Mac host
    pd_jobs, pdats = pdat_jobs(starting(PDAT))   # Kirby Air Riders' PDAT archives: the PMAP records in byte ranges
    rp_jobs, rpfs = rpf_jobs(starting(RPF6), main_v)   # Red Dead Redemption's RPF6 archives, their tables decrypted with the key in main (rpf6.py)
    ea_work, ea_paths = ea_jobs(files, heads, romfs_v, main_v)   # EA BIG4 / EASF / NXSHADER archives; keys come from their own version's main
    diesel_work, diesel_packs = diesel_jobs(files)
    files = [(p, r) for p, r in files if p not in diesel_packs]
    ls_jobs, lsps = lspk_jobs(files)   # Larian's packages: indexed BSHD programs, without reading unrelated assets
    kt_jobs, kits = kit_jobs(files)   # Unravel TWO's KIT shards: chained LZ4 resources and Phyre effects
    tt_jobs, ttdats = ttdat_jobs(files)   # TT Games' DATs: only indexed .nnx_shaders, Oodle through the game's own decoder
    dn_jobs, datnxs = datnx_jobs(files)   # TT Games / Double Eleven .DATNX archives: raw and LZHAM resources probed with ttdat_programs
    sd_jobs, sdfs = snowdrop_sdf_jobs(files, heads)   # Snowdrop v43+ WEST .sdftoc archives (Star Wars Outlaws), indexed .mcache shader records (stored or Oodle)
    pk_jobs, pkas = falcom_pka_jobs(starting(FALCOM_PKA))   # PH3/Falcom deduplicated .pka archives (Trails into Reverie)
    sp_jobs, spkhs = shift_pkh_jobs(files, heads)   # Shift / Marvelous .pkh / .pk archives (GOD EATER 3)
    ba_jobs, ba_paths = bigant_blobset_jobs(files, heads)   # Big Ant Studios data-0.blobset.nx (Cricket 24): schedules shaders.blob and skips hashed non-shader assets
    bn_jobs, bn_paths = bns_dat_jobs(files, main_v)   # Bandai Namco sector-aligned .DAT archives (GO VACATION: DISC.DAT, RIZ/RIZ.DAT, SHD/SHD.DAT)
    mt_jobs, mt_paths = metaltech_mt_jobs(files)   # Metalhead PhyreEngine .mt / .mt.index raw-deflate archives (Super Mega Baseball 3)
    id_jobs, id_paths = idrk_jobs(files, heads)   # large Koei Tecmo IDRK / PDRK archives (Wo Long's 6.13 GB 0x38f972af.fdata) split at entry boundaries
    big += id_jobs + bn_jobs + ba_jobs + mt_jobs + vc_work + ea_work + diesel_work + pak_jobs + tr_jobs + ue_jobs + bd_jobs + arc_jobs + pz_jobs + ck_jobs + mv_jobs + d3_jobs + ca_jobs + cr_jobs + zp_jobs + ah_jobs + fb_jobs + fg_jobs + pd_jobs + rp_jobs + ls_jobs + kt_jobs + tt_jobs + dn_jobs + sd_jobs + pk_jobs + sp_jobs + idcl_jobs(idcl_files)
    files = [(p, r) for p, r in files if not linkdata_jobs(p, r) and p not in id_paths and p not in bn_paths and p not in ba_paths and p not in mt_paths and p not in paks and p not in trp and p not in uep and p not in bdts and p not in arcs and p not in pkzs and p not in cpks and p not in mvgls and p not in d3s and p not in cascs and p not in cras and p not in zips and p not in arhs and p not in fbs and p not in forges and p not in pdats and p not in rpfs and p not in lsps and p not in kits and p not in ttdats and p not in datnxs and p not in ea_paths and p not in sdfs and p not in pkas and p not in spkhs]
    return big, files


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


def source_files(romfs, tag=''):
    """Physical or image-backed inputs, with portable slash-separated source labels."""
    return sorted((os.path.join(dp, f), (tag + '/' if tag else '') + os.path.relpath(os.path.join(dp, f), romfs).replace(os.sep, '/'))
                  for dp, _, fs in os.walk(romfs) for f in fs)


def mod_files(mods_v):
    """Files of RomFS mod folders, the first folder winning a relative path (as the host layers DM_ROMFS_OVERLAY)."""
    chosen = {}
    for folder in mods_v:
        for path, rel in source_files(folder): chosen.setdefault(rel, path)
    return [(path, 'mods/' + rel) for rel, path in sorted(chosen.items())]


def mod_zs_dicts(mods_v):
    """Zstd dictionaries from RomFS mod folders (first folder winning), recording any unreadable pack instead of aborting."""
    out, bad = {}, []
    for folder in reversed(mods_v):
        try: out.update(zs_dicts(folder))
        except (Exception, SystemExit) as e:
            bad.append(unreadable_why(e, f'mods/{os.path.basename(os.path.normpath(folder))}/Pack/ZsDic.pack.zs'))
    return out, bad


def mod_unreal_archives(mods_v, main_v):
    """Report mod folders that hold Unreal shader code archives, which offline mod scanning does not decode."""
    out = []
    for folder in mods_v:
        try:
            if uepak.unreal_paks(folder, inline=False, mains=main_v) or uepak.io_shader_tocs(folder):
                out.append(f'{folder}: Unreal shader code archives')
        except (Exception, SystemExit) as e:
            out.append(unreadable_why(e, folder))
    return out


def unity_common_strings(img):
    import unityfs
    try: return unityfs.common_strings(img)
    except ValueError: return None   # not a Unity game


def check_mods(romfs_v, main_v, mods_v, dlc_v=()):
    """Scan RomFS mod folders alone and print counts plus a content digest of their shaders (and any Unity files needing game bundle type trees).
    Lets build_ipa_from_nsp.py skip re-splitting when mods add no shaders or when only non-shader mod files change."""
    global TARGET_NVN2
    import tempfile
    mfiles = mod_files(mods_v)
    if not mfiles:
        print('mod shaders: 0; deferred: 0; unread: 0')
        return
    TARGET_NVN2 = sdk_target_nvn2(main_v)
    zdicts = {k: v for r in romfs_v + dlc_v for k, v in zs_dicts(r).items()}
    mz, unread = mod_zs_dicts(mods_v)
    zdicts.update(mz)
    common = unity_common_strings(nso_image(main_v[0])) if main_v else None
    J = int(os.environ.get('J', '8'))
    roots = romfs_v + dlc_v + mods_v
    yaz0_ok = _YAZ0_NATIVE and yaz0_native() is not None
    with tempfile.TemporaryDirectory() as spool_dir:
        with cf.ProcessPoolExecutor(J, initializer=_pool_init, initargs=(common, {}, zdicts, roots, yaz0_ok, TARGET_NVN2, spool_dir)) as ex:
            paths = list(dict.fromkeys(p for p, _ in mfiles))
            batches = (paths[i:i + 2048] for i in range(0, len(paths), 2048))
            heads = dict(zip(paths, (head for batch in ex.map(file_heads, batches) for head in batch)))
            with reuse_descriptors(roots):
                try: big, small = plan_jobs(mfiles, heads, romfs_v, main_v)
                except (Exception, SystemExit) as e:
                    unread.append(unreadable_why(e, 'mods'))
                    big, small = [], []
            n = len(big) + len(small)
            results = pooled(ex, big, n) + pooled(ex, small, n, len(big), chunk=16)
        trees, defer = {}, []
        for *_, extra in results:
            if isinstance(extra, DeferredUnity):
                defer.append(extra.args)
                trees.update(extra.trees)
            elif isinstance(extra, dict): trees.update(extra)
        if defer:
            import unityfs
            results = [(*found, {}) if isinstance(extra, DeferredUnity) else (*found, extra) for *found, extra in results]
            for k in unityfs.KNOWN_TREES: trees.setdefault(k, unityfs.known_tree(*k))
            with cf.ProcessPoolExecutor(J, initializer=_pool_init, initargs=(common, trees, zdicts, roots, yaz0_ok, TARGET_NVN2, spool_dir)) as ex:
                results += list(ex.map(scan_file, defer))
        unread += [extra[1] for *_, extra in results if isinstance(extra, tuple)]
        unread += mod_unreal_archives(mods_v, main_v)
        deferred = [(rel, extra.args[0]) for rel, _, _, extra in results if isinstance(extra, DeferredUnity)]
        keys, pairs, _ = merge_keys(results)
        h = hashlib.sha256()
        spool_fhs = {}
        try:
            for key in sorted(keys):
                where, st, raw_ctl, raw_code = keys[key]
                ctl, code = _load_payload(raw_ctl, raw_code, spool_fhs)
                h.update(f'{key}\0{st}\0{where}\0'.encode())
                h.update(hashlib.sha256(ctl).digest())
                h.update(hashlib.sha256(code).digest())
        finally:
            for fh in spool_fhs.values(): fh.close()
        for pair in sorted(pairs):
            h.update(('\0'.join(pair) + '\n').encode())
        for rel, path in sorted(deferred):
            fh = hashlib.sha256()
            with open(path, 'rb') as f:
                while chunk := f.read(1 << 20): fh.update(chunk)
            h.update(f'deferred\0{rel}\0'.encode())
            h.update(fh.digest())
    digest = h.hexdigest()[:32] if (keys or deferred) else ''
    tail = f' (first: {unread[0]})' if unread else ''
    dig = f'; digest: {digest}' if digest else ''
    print(f'mod shaders: {len(keys)}; deferred: {len(deferred)}; unread: {len(unread)}{tail}{dig}')


def sdk_target_nvn2(main_v):
    """Target shader architecture from the SDK beside main: True for Switch 2 (spec: Ounce), False for Switch 1 (non-Ounce sdk present), None if no sdk file is present."""
    saw_sdk = False
    for mainnso in main_v:
        exefs = os.path.dirname(os.path.abspath(mainnso))
        for name in ('sdk', *(f'subsdk{i}' for i in range(8))):
            p = os.path.join(exefs, name)
            if os.path.isfile(p):
                if name == 'sdk': saw_sdk = True
                if b'spec: Ounce' in nso_image(p):
                    return True
    return False if saw_sdk else None


def sdk_is_ounce(main_v):
    """Whether any target build's SDK beside main was compiled for Switch 2 (spec: Ounce)."""
    return sdk_target_nvn2(main_v) is True


def main():
    global TARGET_NVN2
    from profile_guess import glsl_sources
    args = sys.argv[1:]
    if args and args[0] == '--check-mods':
        rest, dlc_v = args[1:], []
        if '--dlc' in rest:
            i = rest.index('--dlc'); dlc_v = json.loads(rest[i + 1]); del rest[i:i + 2]
        if len(rest) != 3: red('usage: shader_split.py --check-mods <RomFS JSON> <main JSON> <mod folders JSON> [--dlc <DLC JSON>]')
        check_mods(json.loads(rest[0]), json.loads(rest[1]), json.loads(rest[2]), dlc_v)
        return
    json_paths, sibling_v, mod_v = False, [], []
    while args and args[0].startswith('--'):
        if args[0] == '--json-paths':
            json_paths = True
            args = args[1:]
        elif args[0] == '--sibling-roms' and len(args) >= 2:
            sibling_v = json.loads(args[1])
            args = args[2:]
        elif args[0] == '--mods' and len(args) >= 2:
            mod_v = json.loads(args[1])
            args = args[2:]
        else:
            break
    romfs_l, main_l, pkg, mapout, factsout = args[:5]
    pairsout = args[5] if len(args) > 5 else None
    psopairsout = args[6] if len(args) > 6 else None   # pso_pairs.tsv: supplemental BAHS program variations and legacy Unity pass-input covers
    dlc_l = args[7] if len(args) > 7 else ''
    if json_paths:
        romfs_v, main_v = json.loads(romfs_l), json.loads(main_l)
        dlc_v = json.loads(dlc_l) if dlc_l else []
    else:
        romfs_v, main_v = romfs_l.split(','), main_l.split(',')
        dlc_v = dlc_l.split(',') if dlc_l else []
    # The RomFS and main lists pair one to one; the output is their union (keys are content hashes, shaders shared by versions appear once).
    # The first version's source column is unchanged; later versions are prefixed with their workspace directory name (e.g. v327680): /v327680/Shader/…, main@v327680. They sort after the first version, so existing rows keep their package indices.
    if len(romfs_v) != len(main_v): red(f'{len(romfs_v)} RomFS and {len(main_v)} main: they must pair one to one')
    TARGET_NVN2 = sdk_target_nvn2(main_v)
    registered = read_registered_sources(os.environ.get('DM_SPLIT_REGISTERED_MAP', ''))
    files, results, common = [], [], None
    for i, (romfs, mainnso) in enumerate(zip(romfs_v, main_v)):
        tag = os.path.basename(os.path.dirname(os.path.abspath(romfs))) if i else ''
        files += source_files(romfs, tag)
        img = nso_image(mainnso)
        if not i:
            common = unity_common_strings(img)
        found = []; scan_blob(img, 'main' + ('@' + tag if tag else ''), found)
        if b'.rpkg\0' in img:
            found += glacier_embedded(img, 'main' + ('@' + tag if tag else ''))
        if visual_concepts.HEADER.search(img):
            found.extend(visual_concepts.embedded(img, 'main' + ('@' + tag if tag else ''), vc_oodle))
        found += glslc_shaders(img, 'main' + ('@' + tag if tag else ''), need=False)
        if b'SLLZ' in img:
            import parc

            for offset, data in parc.embedded_shaders(img):
                label = 'main' + ('@' + tag if tag else '')
                found.extend(parc_shaders(data, f'{label}#SLLZ@{offset:#x}'))
        bl_path = 'Data/Shaders/Shader.dat'
        bl_archive = os.path.join(romfs, bl_path)
        if os.path.isfile(bl_archive):
            with open(bl_archive, 'rb') as f:
                found += bl_shader_archive(f.read(), img, '/' + (tag + '/' if tag else '') + bl_path)
        found += tfxo_streams(img, 'main' + ('@' + tag if tag else ''))   # YEBIS's effect file, a zlib stream in main (Pokémon Sword)
        found += retro_main_forms(img, 'main' + ('@' + tag if tag else ''))   # Retro's startup material archive, LZSS in main (Donkey Kong Country: Tropical Freeze)
        if b'spel2:/Data/ShadersNX/' in img:
            found += spelunky_shaders(img, 'main' + ('@' + tag if tag else ''))
        if KHA_SHADER_MAGIC in img:
            found += kha_shaders(img, 'main' + ('@' + tag if tag else ''))
        if b'KPKl' in img or b'bKPK' in img:
            found += keen_pak_shaders(img, 'main' + ('@' + tag if tag else ''))
        if b'#version ' in img and 'glslcCompile' in main_imports(img) and glslc_module(os.path.dirname(os.path.abspath(mainnso))):
            found += dxlib_glsl_shaders(img, 'main' + ('@' + tag if tag else ''))
        if RGXD in img: found += rgxd_shaders(img, 'main' + ('@' + tag if tag else ''))   # RAGE's built-in effects (Red Dead Redemption: 20 in main's data, 168 shaders that shaders.rpf lacks)
        if CGSB in img: found += cgsb_scan(img, 'main' + ('@' + tag if tag else ''))   # FromSoftware Switch 2 embedded CGSB shaders in main
        found += raw_shaders(img, 'main' + ('@' + tag if tag else ''),
                             {c if nvn2_ctl(c) else c[:struct.unpack_from('<I', c, 0x20)[0]] for _, _, c, _ in found})
        # NROs the game decodes at run time (Mario Tennis Fever: main is a boot stub, and the real code's data holds 11 shaders the game draws its UI and sky with): scanned like main, as no RomFS file holds them
        if not i:
            for n in boot_nros():
                scan_blob(open(n, 'rb').read(), f'main/{os.path.basename(n)}', found)
        # GLSLC outputs the game compiles at run time, captured on the Mac (hle_glslc.c): <version dir>/glslc_capture, or DM_GLSLC_CAPTURE. A game needs them when main holds GLSL sources and
        # calls glslcCompile in a module it loads (Fire Emblem: Three Houses; profile_guess.py shader_sources). Captain Toad: Treasure Tracker imports it with agl's GLSL sources, but no module defines it
        cap = os.environ.get('DM_GLSLC_CAPTURE') or os.path.join(os.path.dirname(os.path.abspath(romfs)), 'glslc_capture')
        names = sorted(f for f in os.listdir(cap) if f.endswith('.glslc') and not f.startswith('._')) if os.path.isdir(cap) else []   # AppleDouble metadata beside captures on external drives
        if not names and glsl_sources(img) and 'glslcCompile' in main_imports(img) and glslc_module(os.path.dirname(os.path.abspath(mainnso))):
            print(f'[RED] main holds GLSL sources and imports glslcCompile, but there are no captured GLSLC outputs in {cap}: the shaders the game compiles at run time will have no translation (the NSP script checks an empty capture against the offline split)', flush=True)
        for nm in names: found += glslc_shaders(open(os.path.join(cap, nm), 'rb').read(), f'/glslc_capture/{nm}')
        # Unreal Engine shader code archives decoded on the Mac (uepak.py): <version dir>/ue_shaders, or DM_UE_SHADERS; needed when the RomFS has Unreal paks
        ued = os.environ.get('DM_UE_SHADERS') or os.path.join(os.path.dirname(os.path.abspath(romfs)), 'ue_shaders')
        names = sorted(f for f in os.listdir(ued) if f.endswith('.ushaderbytecode') and not f.startswith('._')) if os.path.isdir(ued) else []   # AppleDouble metadata, not decoded shader archives
        if not names and uepak.unreal_paks(romfs, inline=False, mains=[mainnso]): red(f'the RomFS has Unreal paks, but there are no decoded shader code archives in {ued} (the NSP script writes them)')
        for nm in names: found += ue_shaders(open(os.path.join(ued, nm), 'rb').read(), f'/ue_shaders/{nm}')
        if TARGET_NVN2 is not None:
            found = [x for x in found if bool(nvn2_ctl(x[2])) == TARGET_NVN2]
        results.append(('main', uniq_keys(found, registered), var_pairs(found), {}))
    aoc_ued = os.environ.get('DM_AOC_UE_SHADERS')
    for romfs in dlc_v:
        name = os.path.basename(os.path.normpath(romfs))
        dlc_id = name.removesuffix('.img') if is_image(romfs) else name
        tag = 'aoc/' + dlc_id
        dlc_files = source_files(romfs, tag)
        files += dlc_files
        dlc_dir = os.path.join(aoc_ued, dlc_id) if aoc_ued else ''
        names = sorted(f for f in os.listdir(dlc_dir) if f.endswith('.ushaderbytecode') and not f.startswith('._')) if dlc_dir and os.path.isdir(dlc_dir) else []
        if not names and any(p.endswith(('.pak', '.utoc')) for p, _ in dlc_files) and (uepak.unreal_paks(romfs, inline=False, mains=main_v) or uepak.io_shader_tocs(romfs)):
            red(f'{tag}: the DLC has Unreal shader code archives, but none were decoded into {dlc_dir or "DM_AOC_UE_SHADERS"} (the NSP script writes them)')
        if names:
            found = []
            for nm in names: found += ue_shaders(open(os.path.join(dlc_dir, nm), 'rb').read(), f'/{tag}/ue_shaders/{nm}')
            if TARGET_NVN2 is not None:
                found = [x for x in found if bool(nvn2_ctl(x[2])) == TARGET_NVN2]
            results.append((f'{tag}/ue_shaders', uniq_keys(found, registered), var_pairs(found), {}))
    sib_roms = sibling_v if TARGET_NVN2 else []
    for romfs in sib_roms:
        name = os.path.basename(os.path.normpath(romfs))
        tag = 'program/' + (name.removesuffix('.img') if is_image(romfs) else name)
        files += source_files(romfs, tag)
    zdicts = {k: v for r in romfs_v + dlc_v for k, v in zs_dicts(r).items()}   # Tears of the Kingdom's zstd dictionaries (zs_dicts)
    mfiles = mod_files(mod_v) if mod_v else []
    mod_bad = []
    if mod_v:
        mz, mz_bad = mod_zs_dicts(mod_v)
        zdicts.update(mz)
        mod_bad.extend(mz_bad)
    # First pass: every file; Unity bundles carry type trees, and the Shader trees are collected on the way. Second pass: Unity serialized files without type trees are scanned again with the borrowed trees
    J = int(os.environ.get('J', '8'))
    roots = romfs_v + dlc_v + sib_roms + mod_v
    yaz0_ok = _YAZ0_NATIVE and yaz0_native() is not None   # compile yaz0.c once before spawning workers so a cold cache does not run J parallel builds or repeat failure warnings
    os.makedirs(pkg, exist_ok=True)
    spool_dir = os.path.join(pkg, '.split_tmp')
    shutil.rmtree(spool_dir, ignore_errors=True)
    os.makedirs(spool_dir, exist_ok=True)
    try:
        with cf.ProcessPoolExecutor(J, initializer=_pool_init, initargs=(common, {}, zdicts, roots, yaz0_ok, TARGET_NVN2, spool_dir)) as ex:
            paths = list(dict.fromkeys(p for p, _ in files + mfiles))
            batches = (paths[i:i + 2048] for i in range(0, len(paths), 2048))
            heads = dict(zip(paths, (head for batch in ex.map(file_heads, batches) for head in batch)))
            with reuse_descriptors(roots):
                big, files = plan_jobs(files, heads, romfs_v, main_v)
                mod_big, mod_small = [], []
                if mfiles:
                    # Plan mod archives separately so patch-view archives (RE Engine kpka.jobs) do not overwrite game entries and a malformed mod index cannot abort the game's split.
                    try: mod_big, mod_small = plan_jobs(mfiles, heads, romfs_v, main_v)
                    except (Exception, SystemExit) as e: mod_bad.append(unreadable_why(e, 'mods'))
            big += mod_big; files += mod_small
            n = len(big) + len(files)
            results += pooled(ex, big, n) + pooled(ex, files, n, len(big), chunk=16)
        trees, defer = {}, []
        for rel, uniq, pr, extra in results:
            if isinstance(extra, DeferredUnity):
                defer.append(extra.args)
                trees.update(extra.trees)
            elif isinstance(extra, dict): trees.update(extra)
        if defer:
            # a hash no bundle supplied takes the layout unityfs.py has for it (KNOWN_TREES); only here, so files a bundle lends a tree to keep their place in the tables (Ace Attorney's built-ins)
            import unityfs
            for k in unityfs.KNOWN_TREES: trees.setdefault(k, unityfs.known_tree(*k))
            with cf.ProcessPoolExecutor(J, initializer=_pool_init, initargs=(common, trees, zdicts, roots, yaz0_ok, TARGET_NVN2, spool_dir)) as ex: again = list(ex.map(scan_file, defer))
            for rel, uniq, pr, extra in again:
                if isinstance(extra, DeferredUnity):
                    if rel.startswith('mods/'):
                        mod_bad.append(f'{rel}: Unity serialized file without type trees')
                    else:
                        red(f'{rel}: Unity serialized file without type trees, and no bundle has a Shader type tree of the same hash to borrow')
            results += again
        bad = [extra for rel, *_, extra in results if isinstance(extra, tuple) and not rel.startswith('mods/')]
        mod_bad += [extra[1] for rel, *_, extra in results if isinstance(extra, tuple) and rel.startswith('mods/')]
        if mod_v: mod_bad += mod_unreal_archives(mod_v, main_v)
        if bad: print(f'[RED] {sum(e[2] for e in bad)} file(s) could not be read, their shaders are left out (first: {bad[0][1]})', flush=True)   # build_ipa_from_nsp.py reads this line
        if mod_bad: print(f'mod shaders unread: {len(mod_bad)} (first: {mod_bad[0]})', flush=True)
        play_pairs = set()
        if len(args) > 8:
            played, play_pairs = glslc_play(args[8])
            results.append(('glslc_play', played, set(), {}))   # game files, boot captures and DLC retain ownership of any keys they share with play captures
        mod_pairs = set()
        merged_inputs = []
        for r in results:
            if r[0].startswith('mods/'):
                mod_pairs.update(r[2])
                merged_inputs.append((r[0], r[1], set(), r[3]))
            else:
                merged_inputs.append(r)
        keys, pairs, per_src = merge_keys(merged_inputs, registered)
        pairs.update(pair for pair in mod_pairs if any(k in keys and keys[k][0].startswith(MODS_SOURCE) for k in pair[:3]))
        pairs.update(pair for pair in play_pairs if any(k in keys and keys[k][0].startswith('/glslc_play/') for k in pair[:3]))
        mesh = {(a, b, c) for a, b, *t in pairs if len(t) == 2 and t[1] == 'mesh' for c in (t[0],)}; pairs -= {(a, b, c, 'mesh') for a, b, c in mesh}
        geo = {(a, b) for a, b, *t in pairs if t == ['geo']}; pairs -= {(a, b, 'geo') for a, b in geo}
        prog = {(a, b) for a, b, *t in pairs if t == ['prog']}
        pso_cover = {(a, b) for a, b, *t in pairs if t == ['cover']}
        pairs = {x for x in pairs if len(x) == 2}
        prog -= pairs
        pso_cover -= pairs | prog
        sp, cover = separable_pairs(keys, pairs | prog)
        sp_cover = sp - pairs   # synthetic single-stage covers stay separate from real variation pairs so pso_offline.py and pso_prebuild skip them while dmsh_build.py still pads outputs
        if cover: print(f'single-stage programs: {len({v for v, _ in sp}):,} vertex shaders are paired with a cover of {len(cover)} pixel shader(s) ({" ".join(cover)})')
        rows, facts, stat = write_packages(pkg, keys)
    finally:
        shutil.rmtree(spool_dir, ignore_errors=True)
    with open(mapout, 'w') as f:
        kinds = ' / '.join(k for k, hit in (('BNSH / BAHS', any('#BNSH@' in r[4] or '#BAHS@' in r[4] for r in rows)), ('Monolith HCPS / SLCT', any('#HCPS@' in r[4] for r in rows)), ('Unity Shader', any('#var' in r[4] and '#HCPS@' not in r[4] and '#PMAP@' not in r[4] and '#BNSH@' not in r[4] and '#MSHD#' not in r[4] and '#SDF#' not in r[4] and '#GLSLC@' not in r[4] and '#SNVN@' not in r[4] and '#NVN2@' not in r[4] and '#BSHD#' not in r[4] for r in rows)),
                                            ('Retro Studios SNVN', any('#SNVN@' in r[4] for r in rows)),
                                            ('Retro Studios NVN2', any('#NVN2@' in r[4] for r in rows)),
                                            ('phx PMAP', any('#PMAP@' in r[4] for r in rows)), ('MSHD', any('#MSHD#' in r[4] for r in rows)), ('GLSLC', any('#GLSLC@' in r[4] for r in rows)), ('RE Engine SDF', any('#SDF#' in r[4] for r in rows)),
                                            ('MT Framework SPK', any('#MTSPK@' in r[4] for r in rows)), ('MonoGame MGFX', any('#MGFX@' in r[4] for r in rows)),
                                            ('PlatinumGames shader objects', any('#PGSO' in r[4] for r in rows)),
                                            ('Snowdrop shader objects', any('#SNOWDROP@' in r[4] for r in rows)),
                                            ('Liquid Engine shaders', any('#LIQUID@' in r[4] for r in rows)),
                                            ('Saber shader caches', any('#SDC@' in r[4] for r in rows)),
                                            ('Larian BSHD', any('#BSHD#' in r[4] for r in rows)),
                                            ('Needle', any('#NEEDLE@' in r[4] for r in rows)),
                                            ('Visual Concepts ZIP shaders', any('#VC@' in r[4] for r in rows)),
                                            ('Unreal Engine shader code archives', any('#UE' in r[4] for r in rows)),
                                            ('Media.Vision NXSH', any('#NXSH@' in r[4] for r in rows)),
                                            ('Telltale effect packs', any('#TTFX@' in r[4] for r in rows))) if hit)
        f.write(f'# kind: evidence  {NOTE} ({kinds} in RomFS + main) → control section + code area keys (dm/gfx/tools/shader_split.py)\n')
        f.write('# column 5 names the chosen source of each key, a copy in the game before one in an add-on; no PC shader pairing supplied\n')
        f.write('package\tindex\tstage\tdm_ctl_sha16\tsource\n')
        for r in rows: f.write('\t'.join(map(str, r)) + '\n')
    # Hand-written facts the machine code cannot give (the profile's shader_facts_manual.tsv, same row format) are merged over the generated ones, so the table stays reproducible
    manual = GAME.table('shader_facts_manual.tsv')
    if os.path.exists(manual):
        for ln in open(manual):
            if ln.strip() and not ln.startswith('#'): k, v = ln.rstrip('\n').split('\t', 1); facts[k] = {**facts.get(k, {}), **json.loads(v)}
    with open(factsout, 'w') as f:
        f.write('# Answer table for translation queries (generated by dm/gfx/tools/shader_split.py, do not edit): key <TAB> fact JSON. No PC shader pairing supplied: only the thread group / shared memory of compute shaders (taken from the control section); other queries get the translator defaults\n')
        for k in sorted(facts): f.write(k + '\t' + json.dumps(facts[k], sort_keys=True, separators=(',', ':')) + '\n')
    if pairsout:
        with open(pairsout, 'w') as f:
            f.write('# kind: evidence  vertex / pixel shader pairs within BNSH variations (generated by dm/gfx/tools/shader_split.py, do not edit): vertex key <TAB> pixel key\n')
            for a, b in sorted(pairs): f.write(f'{a}\t{b}\n')
            if sp_cover:
                f.write('# cover: single-stage padding pairs (for vertex output padding only; skipped by pso_offline.py and pso_prebuild)\n')
                for a, b in sorted(sp_cover): f.write(f'{a}\t{b}\n')
    if psopairsout:
        with open(psopairsout, 'w') as f:
            f.write('# kind: evidence  supplemental vertex / pixel shader pairs (BAHS program variations and legacy Unity pass-input covers) for vertex output padding and the pipeline prebuild (generated by dm/gfx/tools/shader_split.py, do not edit): vertex key <TAB> pixel key\n')
            for a, b in sorted(prog): f.write(f'{a}\t{b}\n')
            if pso_cover:
                f.write('# cover: legacy Unity pass-input padding pairs (for vertex output padding only; skipped by pso_offline.py and pso_prebuild)\n')
                for a, b in sorted(pso_cover): f.write(f'{a}\t{b}\n')
    if pairsout:   # beside the pair table: geo_pairs.tsv and mesh_pairs.tsv (var_pairs); the NSP script checks or keeps them as it does pso_pairs.tsv
        with open(os.path.join(os.path.dirname(os.path.abspath(pairsout)), 'geo_pairs.tsv'), 'w') as f:
            f.write('# kind: evidence  vertex / geometry shader pairs within shader variations, for mesh libraries (generated by dm/gfx/tools/shader_split.py, do not edit): vertex key <TAB> geometry key\n')
            for a, b in sorted(geo): f.write(f'{a}\t{b}\n')
        with open(os.path.join(os.path.dirname(os.path.abspath(pairsout)), 'mesh_pairs.tsv'), 'w') as f:
            f.write('# kind: evidence  task / mesh / pixel shader triples within shader variations, for mesh pipeline bases (generated by dm/gfx/tools/shader_split.py, do not edit): M <TAB> task key (or -) <TAB> mesh key <TAB> pixel key (or -)\n')
            for a, b, c in sorted(mesh): f.write(f'M\t{a}\t{b}\t{c}\n')
    print(f'shaders: {len(rows)} (' + ', '.join(f'{STAGE_NAME[s]} {n}' for s, n in sorted(stat.items())) + '); sources ' + ', '.join(f'{g} {n}' for g, n in per_src.most_common()) + f'; compute shader answers {len(facts)} rows' + (f'; variation pairs {len(pairs)}' + (f' (+ {len(sp_cover)} cover)' if sp_cover else '') if pairsout else ''))

if __name__ == '__main__':
    import nso
    try: main()
    except nso.Error as e: red(str(e))   # a damaged code module
