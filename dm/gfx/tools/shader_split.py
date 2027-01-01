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
#   · MGFX as MGFX (MonoGame effects, Celeste, Bastion): the effects in its XNB files and SpriteBatch's in main, each shader a control section and a code area (version 5: a whole GLSLC output), see mgfx_effect
#   · dvdbnd (FromSoftware, Dark Souls Remastered): GLSLC outputs in the BND3 archives (DCX zlib entries) of the .bdt files, indexed by the .bhd5 beside each, see bhd5_entries and bdt_shaders
#   · data.arc (Super Smash Bros. Ultimate, smash_arc.py): GLSLC outputs in its SSBH shader databases and BNSH in its effects and UI layouts, each of its current files (zstd) scanned, see smash_arc_jobs
#   · PKZ (PlatinumGames, Bayonetta 3): shader objects (VSO / PSO / CSO / HSO / DSO, a control section and a code area each) in the DAT archives of the PKZ entries (Oodle Kraken, decoded by the
#       game's own decoder in the Mac host), see pkz_entries, pgdat_members as pgdat_members and pg_shader as pg_shader
#   · CRA (Camelot, Mario Tennis Fever): BNSH in the FSHA, VFXB and SARC members of the NARC containers in rom:/42, its files scrambled and listed only in the NRO the game decodes at run time, see cra.py and cra_jobs
#   · HSPK (Sega Fenrir, Valkyria Chronicles 4): gzip-compressed BNSH in NSGZ as NSGZ records of the HSG shader package and main, see nsgz_shaders as nsgz_shaders
#   · CPK (CRI's file system, Bayonetta 2): BNSH files ('.vso' / '.pso') in the PlatinumGames DAT archives of the CPK entries (CRILAYLA entries, cpk.py), see cpk_jobs
#       NieR:Automata's DAT members instead prefix length-delimited NVN code and control sections with a binding table (pg_sized_shader as pg_sized_shader)
#   · HNSHV002 (Needle, Persona 5 Royal): NVN section descriptors in the shader containers embedded in main and the GSC files of its CPK archives, see needle_shaders as needle_shaders
#   · GFPAK (Game Freak, Pokémon Sword, Pokémon Legends: Arceus): BNSH entries of the archives under bin/archive (Sword's LZ4; Arceus's Oodle Kraken, decoded by the game's own decoder in the Mac host), see gfpak_members
#   · .tfxo (Silicon Studio's YEBIS post effects, Pokémon Sword): control sections each followed by its code area, in a zlib stream in main, see tfxo_streams and tfxo_shaders
#   · Diablo III's packages (Diablo III: Eternal Collection's .cpk files, not CRI's): control sections each followed by its code area in the zlib streams of the game's SNO assets, see d3cpk.py and d3cpk_shaders
#   · CASC (Blizzard's storage, Diablo II: Resurrected's data/*.data with text manifests, casc.py): every current file decoded and scanned; its shaders are SHAD containers of BTCD records, see casc_jobs and shad_shaders as shad_shaders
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
#   · CIVBSF (Firaxis, Civilization VI / VII): indexed NVBC / GLSLC or code/control payloads, see civbsf_shaders as civbsf_shaders
#   · Anvil / Scimitar forges (Ubisoft, forge.py): version 28 (Immortals Fenyx Rising, 'GPUCODEONLY' records in Oodle containers and loose ShaderDataNVN.bin), versions 25 / 31 (Assassin's
#     Creed: The Ezio Collection, control sections followed by code areas in Oodle blocks), and version 27 (Assassin's Creed III Remastered, BNSH in LZO1X blocks), see forge_jobs and forge_shaders
#   · IPK (Ubisoft's UbiArt, Rayman Legends: Definitive Edition v7, Just Dance 2022 v5): whole GLSLC outputs in the .fxb effect files of bundle_*.ipk (zlib entries), see ipk_shaders
#   · Diesel (PAYDAY 2): BNSH programs in zlib-compressed shader resources indexed by bundle_db.blb and stream headers, see diesel_bundle.py
#   · APF (Vector Unit, Beach Buggy Racing 2: Island Adventure): whole GLSLC outputs in the VuShaderAsset entries (LZ4 blocks) of Assets.apf, see apf_entries and apf_shaders
#   · Falcom .pkg / .pka (Trails into Reverie): headerless .pkg tables (LZ4 block or zstd entries) and deduplicated .pka archives (0x7ff7cf0d) holding BNSH or Phyre RYHP GLSLC effects, see falcom_pkg, falcom_pka_jobs
#   · Shift / Marvelous .pkh / .pk (GOD EATER 3): big-endian PKH\0 index paired with a .pk blob of zlib-compressed or stored entries holding KPKy containers of BNSH shaders, see shift_pkh_jobs
#   · NXSD (TETRIS THE GRAND MASTER 4): descriptor-referenced NVN control sections and code areas, one stage per entry; see nxsd_shaders
#   · HBH1 (Level-5): a single NVN stage in an NXGL block, inside CRI CPK archives or loose; see hbh1_shader as hbh1_shader
#   · NNDXDHSC (Level-5): a single NVN or NVN2 stage (.vsb/.fsb/.gsb/.esb/.csb) with 0x80-byte header, inside CRI CPK archives or loose; see nndxdhsc_shader as nndxdhsc_shader
#   · VFS3 (Level-5): GLSLC outputs in the shader assets of indexed archives with zstd block bodies; see vfs3.py
#   · MVGL / NXSH (Media.Vision, Digimon Story Time Stranger): MDB1 archives (wide 64-bit LZ4 or legacy 32-bit doboz, mvgl.py) whose .shad entries and embedded main records are NXVS / NXFS / NXCS containers with control and code spans; see mvgl_jobs and nxsh_shader as nxsh_shader
#   · VFS2 (Cornfox & Bros., Oceanhorn: Monster of Uncharted Seas): indexed archives (directory table, file table, optional name table) holding GLSLC outputs stored raw, bitwise-inverted, or length-prefixed zlib; see vfs2_shaders
#   · SHADERS\0 (DrinkBox Studios, Guacamelee! STCE / Guacamelee! 2): indexed whole-file shader container (shaders.dat.nx) with string table, uniform descriptors, per-shader {header, uniforms, code area, control section} blobs and trailing 29-byte entry table; see dbx_shaders
#   · BSA (Bethesda's Creation Engine, Skyrim): .fxp packs with separate vertex, pixel and compute records, each holding NVN control and code sections; see bsa_shaders
#   · PPKG (Kylotonn's KT Engine, WRC Generations): LZ4-compressed .PFX effects containing NVN code areas followed by their control sections; see ppkg_shaders
#   · PARC (Yakuza Kiwami): GLSLC outputs in SLLZ-compressed effects and stages, see parc.py
#   · BPAK (Jade, Beyond Good & Evil - 20th Anniversary Edition): LZ4-compressed .sbc records with separate NVN stages; see bpak_shaders
#   · BL (Tactics Ogre: Reborn): a scrambled ZIP member in Data/Shaders/Shader.dat holds an ARC with GLSLC outputs, see bl_shader_archive
#   · Kha / Kinc (CrossCode): Haxe Unserializer Bytes strings (s<len>:<haxe-base64>) in main, each decoding to {u32 control_len, control, u32 code_len, code, reflection}, see kha_shaders
#   · CPCK (CryEngine, Crysis 2 / 3 Remastered): shader cache files (.fxcb) inside backslash-named .pak zip archives, v10 tail directory, Okumura space-filled LZSS, bare GLSLC code + control records, see local_zip_member and cpck_shaders as cpck_shaders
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
import collections as collections, concurrent.futures as cf, hashlib, json, os, re, shutil, struct, subprocess as subprocess, sys, time, zlib
from contextlib import ExitStack
from multiprocessing.util import Finalize
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../../tools'))
from decomp import ZSTD_MAGIC, zs_dict_id as zs_dict_id
from romfs import os, open, is_image, reuse_descriptors
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../games')); import game as _game
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import uepak, visual_concepts
from halley_pack import MAGIC as HALLEY_PACK, shader_members as halley_shader_members
import diesel_bundle
from vfs3 import HEADER as VFS3, shader_members as vfs3_shader_members
from shader_binary import (CS_MAGIC as CS_MAGIC, CTL_MAGIC, GFX_MAGIC, NVN2_KEY_CTL as NVN2_KEY_CTL,
                           UE3_TAG as UE3_TAG, check as check, ctl_len as ctl_len, nvn2_ctl,
                           nvn2_stage as nvn2_stage, red, span as span, ue3_chunk_start as ue3_chunk_start,
                           ue3_package as ue3_package, zstd_mod as zstd_mod)
from split import (blob as _blob, compression as _comp, containers as _cont, engines as _eng,
                   formats as _fmt, glslc as _glslc, nvn as _nvn, records as _rec)   # noqa: F401
from split.blob import (GENERIC_EMBEDDED as GENERIC_EMBEDDED, GENERIC_NEEDLES, GENERIC_READ_MAX as GENERIC_READ_MAX,
                        GenericHits as GenericHits, SCAN_CHUNK as SCAN_CHUNK, scan_blob as scan_blob,
                        scan_generic_hits as scan_generic_hits)
from split.compression import (EMZ, GZIP_FLOOR as GZIP_FLOOR, LZ4_FRAME_MAGIC, NEST as NEST, NSGZ_MAX as NSGZ_MAX,
                               YAZ0_RATIO as YAZ0_RATIO, YAZ0_REF as YAZ0_REF, YAZ0_RUNS as YAZ0_RUNS,
                               ZLIB_HEAD as ZLIB_HEAD, _zlib_header as _zlib_header,
                               aplib_decompress as aplib_decompress, cry_lzss as cry_lzss, emz_decode as emz_decode,
                               frame_size as frame_size, inflate_exact as inflate_exact, nested_zstd as nested_zstd,
                               nso_image as nso_image, oodle as oodle, oodle_ask as oodle_ask, oodle_red as oodle_red,
                               oodle_said as oodle_said, oodle_stop as oodle_stop, oodle_supposed as oodle_supposed,
                               retro_lzss8 as retro_lzss8, ungzip, unsized, unzs, unzs_dict as unzs_dict,
                               whole as whole, yaz0 as yaz0, yaz0_native as yaz0_native, zs_dicts,
                               zstd_frame_len as zstd_frame_len)
from split.containers import (ANVIL_FORGE, APF_HEADER as APF_HEADER, BNS_DAT, CASC, CPK, CRA, EA_ARCHIVE,
                              FALCOM_PKA, FALCOM_SKIP_EXT as FALCOM_SKIP_EXT, FORGE as FORGE, FORGE_DATA as FORGE_DATA,
                              KIT, MDB1, NLG4_DICT as NLG4_DICT, NLG4_GROUP as NLG4_GROUP, NLG4_PATCH as NLG4_PATCH,
                              NLG_DICT, PKZL, RPF6, SHIFT_PKH, SHIFT_PKH_SKIP as SHIFT_PKH_SKIP, SMASH_ARC,
                              UBIART_IPK, VU_APF, _bns_dat_ent as _bns_dat_ent, _bns_dat_name as _bns_dat_name,
                              apf_decompress as apf_decompress, apf_entries as apf_entries, apf_shaders as apf_shaders,
                              apf_shaders_f as apf_shaders_f, bns_dat_jobs, bns_dat_shaders, boot_nros, casc_jobs, casc_shaders,
                              cpk_jobs, cpk_shaders, cra_jobs, cra_shaders, d11_pack_shaders, ea_jobs,
                              falcom_decompress as falcom_decompress, falcom_pka_index as falcom_pka_index,
                              falcom_pka_jobs, falcom_pka_shaders, falcom_pkg, falcom_pkg_shaders,
                              fnv1a32 as fnv1a32, forge_entries as forge_entries, forge_jobs, forge_shaders,
                              ipk_shaders, keen_pak_shaders, kit_jobs, kt_shaders, linkdata_index as linkdata_index,
                              linkdata_jobs, linkdata_shaders, mvgl_jobs, mvgl_shaders, mvgl_stem as mvgl_stem,
                              nlg1_shaders as nlg1_shaders, nlg4_place as nlg4_place, nlg4_programs as nlg4_programs,
                              nlg4_shaders as nlg4_shaders, nlg4_unzs as nlg4_unzs, nlg_dict as nlg_dict,
                              nlg_hsog as nlg_hsog, nlg_patch_section as nlg_patch_section, nlg_shaders as nlg_shaders,
                              nlg_walk as nlg_walk, pkz_entries as pkz_entries, pkz_jobs, pkz_shaders, rpf_jobs,
                              rpf_shaders, shift_pkh_index as shift_pkh_index, shift_pkh_jobs, shift_pkh_shaders,
                              smash_arc_jobs, smash_arc_shaders, trinity_shaders, trpfs_jobs,
                              version_archive_jobs as version_archive_jobs, zip_jobs, zip_shaders)
from split.engines import (ANVIL_CODE, ANVIL_NVN2 as ANVIL_NVN2, ANVIL_SBIN, DeferredUnity, FB_CAS, FZLC, NVN2 as NVN2,
                           NV_STAGES as NV_STAGES, RDHS, RDHS_MATERIAL as RDHS_MATERIAL, RDHS_STATIC as RDHS_STATIC,
                           RDHS_SWITCH2 as RDHS_SWITCH2, RFRM, SLCT_MAGIC as SLCT_MAGIC, SNOWDROP_BLOCK as SNOWDROP_BLOCK,
                           SNOWDROP_CACHE as SNOWDROP_CACHE, SNOWDROP_LZ4_HEADER as SNOWDROP_LZ4_HEADER,
                           SNOWDROP_LZ4_MAGIC as SNOWDROP_LZ4_MAGIC, SNOWDROP_NVN2 as SNOWDROP_NVN2,
                           SNOWDROP_RECORD as SNOWDROP_RECORD, SNOWDROP_TOC as SNOWDROP_TOC, SNVN as SNVN,
                           SNVN_STREAM as SNVN_STREAM, UE3_COMPACT_CTL as UE3_COMPACT_CTL,
                           UE3_COMPACT_CTL_LEN as UE3_COMPACT_CTL_LEN, UE3_COMPACT_HDR_LEN as UE3_COMPACT_HDR_LEN,
                           UE3_COMPACT_RE as UE3_COMPACT_RE, UE3_DNBC_CACHE as UE3_DNBC_CACHE, UE3_LZ4_PACKAGE as UE3_LZ4_PACKAGE,
                           UE3_LZ4_VERSION as UE3_LZ4_VERSION, UE_IO, UE_LEGACY, UE_RT_TAG as UE_RT_TAG,
                           UE_SAGE_FREQ_UE4_MESH as UE_SAGE_FREQ_UE4_MESH, UE_SAGE_FREQ_UE5 as UE_SAGE_FREQ_UE5,
                           UE_TAG as UE_TAG, UNITY_NVN2_HEADER as UNITY_NVN2_HEADER, ZLIB_HEADERS as ZLIB_HEADERS,
                           _PAKS as _PAKS, _ue3_compact_template as _ue3_compact_template, anvil_nvn2_shaders as anvil_nvn2_shaders,
                           anvil_shaders as anvil_shaders, arh_entries as arh_entries, arh_jobs, arh_shaders, frostbite_jobs,
                           frostbite_shaders, fzlc_shaders, hcps_shaders as hcps_shaders, lz4_sequence_length as lz4_sequence_length,
                           monolith_cmp_data as monolith_cmp_data, monolith_shaders as monolith_shaders,
                           rdhs_nvn2_payload as rdhs_nvn2_payload, rdhs_nvn2_shaders as rdhs_nvn2_shaders,
                           rdhs_shaders, rdhs_switch2_shaders as rdhs_switch2_shaders, retro_main_forms,
                           rfrm_chunk as rfrm_chunk, rfrm_chunks as rfrm_chunks, rfrm_order as rfrm_order,
                           rfrm_shaders, slct_shaders as slct_shaders, snowdrop_lz4_block as snowdrop_lz4_block,
                           snowdrop_lz4_shaders as snowdrop_lz4_shaders, snowdrop_objects as snowdrop_objects,
                           snowdrop_sdf_jobs, snowdrop_sdf_shaders, snowdrop_sdf_toc as snowdrop_sdf_toc,
                           snowdrop_shaders, snowdrop_wrapped as snowdrop_wrapped, snowdrop_zlib as snowdrop_zlib,
                           snvn_records as snvn_records, snvn_shaders as snvn_shaders, ue3_body as ue3_body,
                           ue3_compact_build as ue3_compact_build, ue3_compact_shaders as ue3_compact_shaders,
                           ue3_dnbc_shaders as ue3_dnbc_shaders, ue3_shaders,
                           ue3_shared_buffers as ue3_shared_buffers, ue3_shared_cache,
                           ue3_shared_shaders as ue3_shared_shaders, ue_inline_shaders as ue_inline_shaders,
                           ue_io_shaders, ue_legacy_jobs, ue_legacy_shaders as ue_legacy_shaders,
                           ue_packages as ue_packages, ue_shaders, unity_asset, unity_code_blobs as unity_code_blobs,
                           unity_common_strings, unity_compute as unity_compute, unity_pass_pairs as unity_pass_pairs,
                           unity_program as unity_program, unity_shaders as unity_shaders, unity_stages as unity_stages,
                           unity_text_glslc as unity_text_glslc, xbc_data as xbc_data)
from split.formats import (BHD5 as BHD5, BIGANT_BLOB, BIGANT_SHADERS_HASH as BIGANT_SHADERS_HASH, BND2,
                           BND2_LAYOUTS as BND2_LAYOUTS, BND3 as BND3, BND4 as BND4, BPAK_SHADER as BPAK_SHADER,
                           BSA105, CIVBSF, CPCK, D3CPK, DATNX, DCX as DCX, FXP_RECORD as FXP_RECORD, G2S as G2S, GFPAK,
                           GODOT_NVN_VARIANT as GODOT_NVN_VARIANT, GODOT_PCK3, HAXE_B64_DEC as HAXE_B64_DEC,
                           HEAPS_CACHE as HEAPS_CACHE, HVP6, HVP_ENTRY as HVP_ENTRY, HVP_HEADER as HVP_HEADER, IDRK,
                           KHA_SHADER_MAGIC, KHA_SHADER_RE as KHA_SHADER_RE, KTGL_DATABIN as KTGL_DATABIN,
                           KTGL_LNK_MAGICS as KTGL_LNK_MAGICS, KTGL_TDPACK as KTGL_TDPACK, LIQUID_ARC,
                           LIQUID_ENTRY as LIQUID_ENTRY, LIQUID_SHADER as LIQUID_SHADER,
                           LIQUID_SHADER_MAGIC as LIQUID_SHADER_MAGIC, LSPK, METALTECH_MT, MTARC, MTSPK as MTSPK, NSGZ as NSGZ,
                           OCTANE_SHADER_EXTS as OCTANE_SHADER_EXTS, OCTANE_ZIP, ONEPACK as ONEPACK, PAK2,
                           PAK2_ENTRY as PAK2_ENTRY, PAK2_SHADER_MAX as PAK2_SHADER_MAX, PDAT,
                           PDAT_CTL as PDAT_CTL, PDAT_PMAP as PDAT_PMAP, PDAT_SPAN as PDAT_SPAN,
                           PDAT_ZSTD as PDAT_ZSTD, PDRK, PPKG2, SPKG, TTCN, TTCZ, TTDAT, VC_ZIP, VFS2,
                           VFS2_MAX as VFS2_MAX, VIPER_CHUNK as VIPER_CHUNK, VIPER_GLSLC as VIPER_GLSLC, VZIP, ZIP,
                           ZSTD_FIRST_BLOCK as ZSTD_FIRST_BLOCK, _OodleZip as _OodleZip, _VFS2_INV as _VFS2_INV,
                           _idrk_header_valid as _idrk_header_valid, _idrk_next_boundary as _idrk_next_boundary,
                           _parse_oodle_zip as _parse_oodle_zip, bdt_jobs, bdt_shaders, bhd5_entries as bhd5_entries,
                           bigant_blob_shaders, bigant_blobset_jobs, bigant_unchunk as bigant_unchunk,
                           bl_shader_archive, bnd2_resources as bnd2_resources, bnd2_shaders,
                           bnd3_members as bnd3_members, bnd4_members as bnd4_members, bpak_shaders, bsa_shaders,
                           bshd_shaders as bshd_shaders, civbsf_shaders as civbsf_shaders, cpck_shaders as cpck_shaders, d3cpk_jobs, d3cpk_shaders,
                           datnx_jobs, datnx_shaders, dcx_bnd4_shaders, diesel_jobs, fb_field as fb_field, fb_refs as fb_refs, fb_root as fb_root,
                           fb_vec as fb_vec, fxp_shaders as fxp_shaders, gdat_shaders, gfpak_members,
                           godot_cache_shaders as godot_cache_shaders, godot_pck_shaders, gust_gz,
                           haxe_b64_decode as haxe_b64_decode, heaps_pak_files, heaps_shaders, hvp_shaders,
                           idcl_jobs, idcl_shaders, idrk_data as idrk_data, idrk_entries as idrk_entries, idrk_jobs,
                           idrk_shaders, idtech_res_jobs, idtech_res_shaders, is_ktgl_lnk, is_shadercache_nx,
                           kha_shaders, kt_gz as kt_gz, ktgl_databin_shaders, ktgl_lnk_inflate as ktgl_lnk_inflate,
                           ktgl_lnk_shaders, ktgl_zl, liquid_index as liquid_index, liquid_names as liquid_names,
                           liquid_shaders, local_zip_member as local_zip_member, lspk_jobs, lspk_shaders,
                           metaltech_mt_index as metaltech_mt_index, metaltech_mt_jobs, metaltech_mt_shaders,
                           mtarc_members as mtarc_members, mtarc_shaders, mtspk_headed as mtspk_headed,
                           mtspk_headed_shaders as mtspk_headed_shaders, mtspk_shaders as mtspk_shaders, nsgz_shaders as nsgz_shaders, octane_shader as octane_shader,
                           open_zip as open_zip, pak2_resource_head as pak2_resource_head, pak2_shaders, pdat_jobs, pdat_shaders,
                           pfx_shaders as pfx_shaders, ppkg_shaders, saber_sdc_blocks as saber_sdc_blocks,
                           saber_sdc_kind as saber_sdc_kind, saber_sdc_shaders as saber_sdc_shaders, shadercache_nx,
                           shadercache_nx_framing as shadercache_nx_framing, spelunky_shaders, ttarch2_shaders,
                           ttcz_chunks as ttcz_chunks, ttcz_inflate as ttcz_inflate, ttdat_jobs,
                           ttdat_programs as ttdat_programs, ttdat_shaders, undcx as undcx, vc_jobs, vc_oodle,
                           vfs2_shaders, vfs_pack as vfs_pack, viper_shader as viper_shader, viper_zip_member as viper_zip_member,
                           zip_member as zip_member)
from split.glslc import (ADJACENT_NVN_HEADERS, ADJACENT_NVN_MAGICS as ADJACENT_NVN_MAGICS, CGSB, DBX,
                         DBX_BLOB_HEAD as DBX_BLOB_HEAD, DBX_ENTRY as DBX_ENTRY, DBX_UNIFORM as DBX_UNIFORM,
                         GLSLC_MAGIC, HBH1, NEEDLE as NEEDLE, NEEDLE_RECORD as NEEDLE_RECORD, NNDXDHSC,
                         NNDXDHSC_STAGE as NNDXDHSC_STAGE, RENDERDRAGON_GRAPHICS as RENDERDRAGON_GRAPHICS,
                         RENDERDRAGON_MATERIAL as RENDERDRAGON_MATERIAL, RGXD, SHAD as SHAD, SHAD_CHUNK as SHAD_CHUNK,
                         _read_exact_pipe as _read_exact_pipe, adjacent_shader as adjacent_shader, adrp_targets as adrp_targets,
                         cgsb_scan, cgsb_shader as cgsb_shader, dbx_shaders, dxlib_glsl_shaders,
                         glslc_layout, glslc_program as glslc_program, glslc_section as glslc_section,
                         glslc_shaders as glslc_shaders, glslc_stage as glslc_stage, glslcobj_shaders,
                         hbh1_shader as hbh1_shader, length_prefixed_code, mshd_shaders as mshd_shaders, needle_shaders as needle_shaders, nndxdhsc_shader as nndxdhsc_shader,
                         noire_vfp_shaders as noire_vfp_shaders, noire_wad_shaders, nvn_loose as nvn_loose, nvn_loose_spans,
                         parc_shaders, raw_shaders, referenced_shader_copy as referenced_shader_copy,
                         rel_targets as rel_targets, renderdragon_nvn_material, rgxd_shaders,
                         shad_record as shad_record, shad_shaders as shad_shaders, ycd_shaders)
from split.mgfx import (LZX_BASE as LZX_BASE, LZX_EXTRA as LZX_EXTRA, LzxError as LzxError,
                        LzxState as LzxState, MGFX as MGFX, XNB_EXTENSIONS as XNB_EXTENSIONS, _Rd as _Rd, _lzx_table as _lzx_table,
                        _xnb_has_effect_reader as _xnb_has_effect_reader, _xnb_varint as _xnb_varint,
                        deflated_xnb_effect, mgfx_effect as mgfx_effect, mgfx_shaders, xnb_decompress)
from split.nvn import (BAHS_VAR as BAHS_VAR, NVNSH as NVNSH, NXSH_RE as NXSH_RE, NXSH_STAGES as NXSH_STAGES, PACX402,
                       PACX4_ROOTS, PGDAT as PGDAT, PG_STAGES as PG_STAGES, PHYRE_STAGE_CLS as PHYRE_STAGE_CLS, SCNE, SHARC,
                       SUMO_MUX, SUMO_NX as SUMO_NX, TFXO as TFXO, bahs_binary_records as bahs_binary_records,
                       bahs_shaders as bahs_shaders, bahs_variations as bahs_variations, bea_members, bnsh_shaders,
                       contiguous_shaders as contiguous_shaders, glacier_embedded, ndsr_shaders as ndsr_shaders, ndve_shaders as ndve_shaders, nxsh_embedded as nxsh_embedded,
                       nxsh_shader as nxsh_shader, nxsd_shaders, pacx402_outer as pacx402_outer, pacx4_parts as pacx4_parts,
                       pacx4_unchunk as pacx4_unchunk, pg_shader as pg_shader, pg_sized_shader as pg_sized_shader, pgdat_members as pgdat_members,
                       phyre_cluster_shaders as phyre_cluster_shaders, phyre_shaders, roul_shaders as roul_shaders,
                       roulibr_networks as roulibr_networks, roulibr_table as roulibr_table, sarc_members as sarc_members, sead_prim_nvn1,
                       sead_prim_shaders as sead_prim_shaders, sharc_shaders, shn_shaders as shn_shaders, sumo_members as sumo_members,
                       sumo_program as sumo_program, sumo_shaders as sumo_shaders, tfxo_shaders as tfxo_shaders, tfxo_streams,
                       var_pairs)
from split.records import (MODS_SOURCE, SINGLE_STAGE as SINGLE_STAGE, STAGE_NAME, STAGES as STAGES, SpoolRef,
                           _load_payload as _load_payload, _spool_close as _spool_close,
                           _spool_digest as _spool_digest, _spool_put as _spool_put, group as group,
                           key_ctl as key_ctl, merge_keys, pixel_input_cover as pixel_input_cover,
                           same_shader as same_shader, separable_pairs, skey as skey, uniq_keys, unreadable_why,
                           write_packages)

GAME = _game.load()   # the current game profile (DM_GAME, required): source group rules and the table header note
GROUPS, NOTE = GAME.pairs('shader_groups'), GAME.get('shader_note')
KEY_SKIP = tuple(int(x, 0) for x in GAME.get('shader_key_skip', '0+0').split('+'))   # control bytes the keys hash as zeros (key_ctl); dm/games/game.py checks the form
_rec.configure_profile(GROUPS, KEY_SKIP)
# The sources are what the game files hold, with no profile switch: GLSLC outputs in main (glslc_shaders), the outputs the game compiles at run time when a capture is there (DM_GLSLC_CAPTURE,
# hle_glslc.c), the shader code archives of Unreal paks once decoded on the Mac (uepak.py, DM_OODLE_JOB, hle_oodle.c); the NSP script decides from the files which of the last two to make


# MGS4's VPAK and Remedy's RFX v9 store the same unaligned NVN code/control pairs as Phyre effects.


# Match the 6 zero bytes spanning ml's high half (u16 0) and the trailing u32 0 right before a Maxwell SPH type/version byte (0x41..0x65).


TARGET_NVN2: bool | None = None   # whether the target program's SDK is Switch 2 (True = Ounce/NVN2, False = NX/NVN1, None = unknown)

def _pool_init(common, trees, zdicts, roots, yaz0_ok=True, target_nvn2: bool | None = None, spool_dir: str | None = None):
    global TARGET_NVN2
    TARGET_NVN2 = target_nvn2
    _eng.configure_unity(common, trees)
    _comp.configure_compression(zdicts, yaz0_ok=yaz0_ok)
    _rec.configure_spool(spool_dir)
    descriptors = ExitStack()
    descriptors.enter_context(reuse_descriptors(roots))
    Finalize(None, _rec._spool_close, exitpriority=1)
    Finalize(None, descriptors.close, exitpriority=0)   # also runs when a forked worker exits


def main_imports(img):   # the names main imports (its dynamic symbols)
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../tools')); import nso_syms
    return {s for s, defined, _ in nso_syms.dynsyms(img) if not defined}

def glslc_module(exefs):   # a module of the profile's that defines glslcCompile, beside main in its ExeFS (profile_guess.py build_sources); None: main's import is never bound
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../tools')); import nso_syms
    for m in GAME.words('modules', 'main'):
        p = os.path.join(exefs, m)
        if m != 'main' and os.path.exists(p) and any(s == 'glslcCompile' and defined for s, defined, _ in nso_syms.dynsyms(_comp.nso_image(p))): return m
    return None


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
        if _rec.SPOOL_DIR is not None and uniq and not isinstance(extra, (DeferredUnity, tuple)):
            uniq = {k: v if isinstance(v[2], SpoolRef) else _rec._spool_put(*v) for k, v in uniq.items()}
        if _rec._SPOOL_FH is not None:
            _rec._SPOOL_FH.flush()
        return rel, uniq, pr, extra
    except (Exception, SystemExit) as e:   # red() is a SystemExit
        why = unreadable_why(e, args[1])
        print(f'[RED] {why} (its shaders are left out)', flush=True)
        return args[1], {}, set(), ('unreadable', why, 1)


def scan_file_in(args):
    import idcl, idtech_res, iga, kpka
    path, rel = args[:2]
    stem, ext = os.path.splitext(path)
    if ext.lower() == '.drp':
        from drp import shader_members

        found = []
        with open(path, 'rb') as f:
            for name, data in shader_members(f, _comp.oodle):
                found.extend(_glslc.glslc_shaders(data, f'/{rel}#{name}'))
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
                stage = _glslc.glslc_stage(ctl, code)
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
                found.extend(_glslc.glslc_shaders(data, f'/{rel}/{name}'))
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
                _blob.scan_blob(record, f'/{rel}#{asset}', shaders)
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
            _blob.scan_blob(d, f'/{rel}#{e[0]}', found)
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
        _cont.nlg_shaders(path, '/' + rel, found)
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
        lost = _eng.ue_legacy_shaders(path, rel, args[2][1], found, *args[2][2:])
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
        pairs, deferred = cpk_shaders(path, rel, args[2], found, trees if not _eng.TREES else dict(_eng.TREES))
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
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d: found += rfrm_shaders(d, '/' + rel, nvn2=TARGET_NVN2)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == VFS2 or (head[:4] == b'VFS3' and not head.startswith(VFS3)):   # Cornfox & Bros. VFS2 archive (vfs2_shaders): indexed GLSLC outputs
        from romfs import mmap
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d: found += vfs2_shaders(d, '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head.startswith(VFS3):
        from romfs import mmap
        with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
            for member, body in vfs3_shader_members(d, '/' + rel):
                found.extend(_glslc.glslc_shaders(body, f'/{rel}{member}'))
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == b'BERG':   # Snowdrop's SDF data slices: shader objects in individual compressed records
        with open(path, 'rb') as f: found += snowdrop_shaders(f.read(), '/' + rel)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == MTARC:   # an MT Framework archive (mtarc_members): its shader package
        mtarc_shaders(open(path, 'rb').read(), '/' + rel, found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:4] == SCNE:   # a Bezel Engine archive (bea_members): each entry scanned as a file of its own (the shaders are BNSH in its .bfsha entries)
        for nm, m in bea_members(open(path, 'rb').read(), '/' + rel): _blob.scan_blob(m, f'/{rel}/{nm}', found)
        return rel, uniq_keys(found), var_pairs(found), trees
    if head[:8] == GFPAK:   # a Game Freak archive (gfpak_members): each entry scanned as a file of its own (the shaders are BNSH entries)
        for nm, m in gfpak_members(open(path, 'rb').read(), '/' + rel): _blob.scan_blob(m, f'/{rel}{nm}', found)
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
            big = f.seek(0, 2) > _blob.GENERIC_READ_MAX; f.seek(0)
            if big: d = stack.enter_context(mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ))
            else: d = f.read(); stack.close(); f = None
        if d[:4] in (b'KPKl', b'bKPK'):   # Kaiko / Keen PakFileDevice archive (aPLib-compressed blocks holding BNSH shaders)
            d = _comp.whole(d); found = keen_pak_shaders(d, '/' + rel)
            if found: return rel, uniq_keys(found), var_pairs(found), trees
        if d[:4] in (b'SHN!', EMZ, HBH1, CPCK) or d[:8] in (CIVBSF, NNDXDHSC) or (d[:4] == ANVIL_SBIN and d[4:8] == b'\x71\0\0\0'):
            _blob.scan_blob(_comp.whole(d), '/' + rel, found)
            return rel, uniq_keys(found), var_pairs(found), trees
        if d[:3] == b'\x1f\x8b\x08':   # standard gzip: Skyward Sword HD's Shaders.arc.gz wraps paired GLSLC outputs
            d = ungzip(_comp.whole(d), '/' + rel); head = d[:16]   # later format probes inspect decoded bytes, not the gzip timestamp
        if head[4:5] == b'\x78' and path.endswith('.gz') and (z := gust_gz(_comp.whole(d))) is not None: d = z; head = d[:16]   # Gust's chunked zlib (gust_gz)
        if head[8:9] == b'\x78' and path.upper().endswith('.ZL_') and (z := ktgl_zl(_comp.whole(d))) is not None: d = z; head = d[:16]   # Team Ninja's sized chunked zlib (ktgl_zl)
        if is_shadercache_nx(d):   # BioShock Remastered / BioShock 2 Remastered RomFS shader cache: zlib blocks joined, then NVN records (shadercache_nx)
            d = _comp.whole(d); found = shadercache_nx(d, '/' + rel, need=False)
            if found: return rel, uniq_keys(found), var_pairs(found), trees
        # Containers the generic prefilter below would drop, read whole by scan_blob: Monolith's, which it also ships loose, without an ARH/ARD archive (Xenoblade DE;
        # DRSM model streams contain several embedded XBC1 resources; DMPA and DMXM model packages (.wimdo) keep plain HCPS programs beside the model: 18 DMPA files hold the only copy
        # of 14 shaders its Switch 2 Edition's prologue draws with, and DMXM monolib/shader/mirror_ball.wimdo holds 6 shaders at +0xd000), and Phyre's effects and FFX/X-2's loose programs, their two lengths before the code, as Thumper's shader cache has (length_prefixed_code, phyre_shaders)
        if d[:4] in (b'HCPS', b'xbc1', b'DRSM', b'DMPA', b'DMXM', b'RYHP') or d[:8] in (b'cmp\0zlib', DBX) + ADJACENT_NVN_HEADERS or d[8:12] == GFX_MAGIC or length_prefixed_code(d):
            _blob.scan_blob(_comp.whole(d), '/' + rel, found)
            return rel, uniq_keys(found), var_pairs(found), trees
        if head[:4] != ZSTD_MAGIC and head[4:8] in (ZSTD_MAGIC, LZ4_FRAME_MAGIC): d = unsized(_comp.whole(d), '/' + rel)   # HAL's .cmp containers (Kirby and the Forgotten Land: 7,201 of them, 5,121 zstd frames with 19,364 BNSH inside and 2,080 LZ4 frames). Read raw, the split found 121 shaders and the game asked for 900 it did not have ("[RED] shader ... is not in the shader map")
        if d[:4] == b'Yaz0': d = _comp.yaz0(_comp.whole(d), '/' + rel)
        if d[:3] == b'XNB' and d[4] == 5 and d[5] & 0xC0 and len(d) > 14:   # a compressed XNB (Stardew Valley: 3,535 LZ4 files, 8 LZX): only effects (EffectReader) carry MGFX shaders, and for LZX the reader names sit in the first block, so it decides whether the rest is worth decoding
            d = _comp.whole(d)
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
            try: pairs = _eng.unity_shaders(_comp.whole(asset), '/' + rel, found, trees if not _eng.TREES else dict(_eng.TREES))
            except unityfs.NoTree: return rel, {}, set(), DeferredUnity(args, trees)
            return rel, uniq_keys(found), var_pairs(found) | {(a, b, 'cover') for a, b in pairs}, trees
        # a SARC may hold Yaz0 or zstd members, or control sections in members no test above names (Tears of the Kingdom Switch 2 Edition's Rouleau archive: an NDSR pack and a bare roulibr network file, the movie's 13 shaders); a NARC packed ones (cra.undo)
        container = (d[:4] in (b'MSHD', b'NDSR', b'NDVE', b'ROUL') or d[:4] == b'NARC' and b'\xfe\xff'.startswith(d[4:6]) or _nvn.roulibr_table(d) or nvn_loose_spans(d)
                     or d[:4] == b'SARC' and (b'Yaz0' in d or ZSTD_MAGIC in d or CTL_MAGIC in d) or bytes(d[:8]) in PACX4_ROOTS or d[:8] in (PACX402, SUMO_MUX) or d[:12] == ANVIL_CODE)
        hits = None
        if container: d = _comp.whole(d)
        elif not isinstance(d, bytes):
            assert f is not None
            hits = _blob.scan_generic_hits(f)
            if hits is None: return rel, {}, set(), {}
        elif not any(n in d for n in GENERIC_NEEDLES): return rel, {}, set(), {}
        if hits is None: _blob.scan_blob(d, '/' + rel, found)
        else: _blob.scan_blob(d, '/' + rel, found, hits=hits)
        # whole GLSLC outputs in a file no other reader takes (FINAL FANTASY TACTICS - The Ivalice Chronicles: its engine's technique files, resources_nx/…/shader/*.tec, 261 outputs beside
        # main's 49). Metroid Dread's MSHD files hold GLSLC outputs too, which mshd_shaders already reads; no other profile's loose files hold any
        if not found and d[:4] != b'MSHD' and (GLSLC_MAGIC in d if hits is None else hits.offsets[GLSLC_MAGIC]):
            found += _glslc.glslc_shaders(d, '/' + rel, need=False) if hits is None else _glslc.glslc_shaders(d, '/' + rel, need=False, offsets=hits.offsets[GLSLC_MAGIC])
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

def glslc_play(manifest):
    """Read whole outputs of the existing host capture. Keep pairs within each file even when just one of their stages needs a new map row."""
    with open(manifest, encoding='utf-8') as f: paths = json.load(f)
    played, pairs = [], set()
    for path in paths:
        label = f'/glslc_play/{os.path.basename(path)}'
        try:
            with open(path, 'rb') as f: data = f.read()
            whole = data.startswith(GLSLC_MAGIC) and glslc_layout(data, 0)[0] == len(data)
            found = _glslc.glslc_shaders(data, label, need=False, offsets=(0,)) if whole else []
        except (OSError, struct.error) as e:
            print(f'[RED] {path}: could not read GLSLC capture: {e}', flush=True)
            continue
        if not found:
            print(f'[RED] {path}: no complete GLSLC shader output', flush=True)
            continue
        played.extend(found)
        pairs.update(var_pairs(found))
    return uniq_keys(played), pairs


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
    common = unity_common_strings(_comp.nso_image(main_v[0])) if main_v else None
    J = int(os.environ.get('J', '8'))
    roots = romfs_v + dlc_v + mods_v
    yaz0_ok = _comp._YAZ0_NATIVE and _comp.yaz0_native() is not None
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
                ctl, code = _rec._load_payload(raw_ctl, raw_code, spool_fhs)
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
                if b'spec: Ounce' in _comp.nso_image(p):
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
        img = _comp.nso_image(mainnso)
        if not i:
            common = unity_common_strings(img)
        found = []; _blob.scan_blob(img, 'main' + ('@' + tag if tag else ''), found)
        if b'.rpkg\0' in img:
            found += glacier_embedded(img, 'main' + ('@' + tag if tag else ''))
        if visual_concepts.HEADER.search(img):
            found.extend(visual_concepts.embedded(img, 'main' + ('@' + tag if tag else ''), vc_oodle))
        found += _glslc.glslc_shaders(img, 'main' + ('@' + tag if tag else ''), need=False)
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
        found += retro_main_forms(img, 'main' + ('@' + tag if tag else ''), nvn2=TARGET_NVN2)   # Retro's startup material archive, LZSS in main (Donkey Kong Country: Tropical Freeze)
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
                _blob.scan_blob(open(n, 'rb').read(), f'main/{os.path.basename(n)}', found)
        # GLSLC outputs the game compiles at run time, captured on the Mac (hle_glslc.c): <version dir>/glslc_capture, or DM_GLSLC_CAPTURE. A game needs them when main holds GLSL sources and
        # calls glslcCompile in a module it loads (Fire Emblem: Three Houses; profile_guess.py shader_sources). Captain Toad: Treasure Tracker imports it with agl's GLSL sources, but no module defines it
        cap = os.environ.get('DM_GLSLC_CAPTURE') or os.path.join(os.path.dirname(os.path.abspath(romfs)), 'glslc_capture')
        names = sorted(f for f in os.listdir(cap) if f.endswith('.glslc') and not f.startswith('._')) if os.path.isdir(cap) else []   # AppleDouble metadata beside captures on external drives
        if not names and glsl_sources(img) and 'glslcCompile' in main_imports(img) and glslc_module(os.path.dirname(os.path.abspath(mainnso))):
            print(f'[RED] main holds GLSL sources and imports glslcCompile, but there are no captured GLSLC outputs in {cap}: the shaders the game compiles at run time will have no translation (the NSP script checks an empty capture against the offline split)', flush=True)
        for nm in names: found += _glslc.glslc_shaders(open(os.path.join(cap, nm), 'rb').read(), f'/glslc_capture/{nm}')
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
    yaz0_ok = _comp._YAZ0_NATIVE and _comp.yaz0_native() is not None   # compile yaz0.c once before spawning workers so a cold cache does not run J parallel builds or repeat failure warnings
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
