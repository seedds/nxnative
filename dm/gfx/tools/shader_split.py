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
import collections, concurrent.futures as cf, glob, hashlib, json, os, re, shutil, struct, subprocess, sys, time, zlib
from contextlib import ExitStack
from multiprocessing.util import Finalize
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../../tools'))
from decomp import ZSTD_MAGIC, lz4_block, zs_dict_id as zs_dict_id, zstd_block
from romfs import os, open, is_image, reuse_descriptors
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../games')); import game as _game
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import uepak, visual_concepts
from halley_pack import MAGIC as HALLEY_PACK, shader_members as halley_shader_members
import diesel_bundle
from vfs3 import HEADER as VFS3, shader_members as vfs3_shader_members
from shader_binary import (CS_MAGIC as CS_MAGIC, CTL_MAGIC, GFX_MAGIC, NVN2_KEY_CTL as NVN2_KEY_CTL,
                           UE3_TAG as UE3_TAG, check, ctl_len as ctl_len, field, nvn2_ctl, nvn2_stage as nvn2_stage,
                           red, span as span, ue3_chunk_start as ue3_chunk_start,
                           ue3_package as ue3_package, zstd_mod)
from split import compression as _comp, engines as _eng, formats as _fmt, glslc as _glslc, nvn as _nvn, records as _rec   # noqa: F401
from split.compression import (EMZ, GZIP_FLOOR as GZIP_FLOOR, LZ4_FRAME_MAGIC, NEST, NSGZ_MAX as NSGZ_MAX,
                               YAZ0_RATIO as YAZ0_RATIO, YAZ0_REF as YAZ0_REF, YAZ0_RUNS as YAZ0_RUNS,
                               ZLIB_HEAD as ZLIB_HEAD, _zlib_header as _zlib_header, aplib_decompress,
                               cry_lzss as cry_lzss, emz_decode, frame_size as frame_size,
                               inflate_exact as inflate_exact, nested_zstd, oodle as oodle,
                               oodle_ask as oodle_ask, oodle_red as oodle_red, oodle_said as oodle_said,
                               oodle_stop as oodle_stop, oodle_supposed as oodle_supposed,
                               retro_lzss8 as retro_lzss8, ungzip, unsized, unzs, unzs_dict as unzs_dict,
                               whole as whole, yaz0 as yaz0, yaz0_native as yaz0_native, zs_dicts, zstd_frame_len)
from split.engines import (ANVIL_CODE, ANVIL_NVN2, ANVIL_SBIN, DeferredUnity, FB_CAS, FZLC, NVN2 as NVN2,
                           NV_STAGES as NV_STAGES, RDHS, RDHS_MATERIAL as RDHS_MATERIAL, RDHS_STATIC as RDHS_STATIC,
                           RDHS_SWITCH2 as RDHS_SWITCH2, RFRM, SLCT_MAGIC, SNOWDROP_BLOCK as SNOWDROP_BLOCK,
                           SNOWDROP_CACHE as SNOWDROP_CACHE, SNOWDROP_LZ4_HEADER as SNOWDROP_LZ4_HEADER,
                           SNOWDROP_LZ4_MAGIC as SNOWDROP_LZ4_MAGIC, SNOWDROP_NVN2 as SNOWDROP_NVN2,
                           SNOWDROP_RECORD as SNOWDROP_RECORD, SNOWDROP_TOC as SNOWDROP_TOC, SNVN as SNVN,
                           SNVN_STREAM as SNVN_STREAM, UE3_COMPACT_CTL as UE3_COMPACT_CTL,
                           UE3_COMPACT_CTL_LEN as UE3_COMPACT_CTL_LEN, UE3_COMPACT_HDR_LEN as UE3_COMPACT_HDR_LEN,
                           UE3_COMPACT_RE as UE3_COMPACT_RE, UE3_DNBC_CACHE as UE3_DNBC_CACHE, UE3_LZ4_PACKAGE as UE3_LZ4_PACKAGE,
                           UE3_LZ4_VERSION as UE3_LZ4_VERSION, UE_IO, UE_LEGACY, UE_RT_TAG as UE_RT_TAG,
                           UE_SAGE_FREQ_UE4_MESH as UE_SAGE_FREQ_UE4_MESH, UE_SAGE_FREQ_UE5 as UE_SAGE_FREQ_UE5,
                           UE_TAG as UE_TAG, UNITY_NVN2_HEADER as UNITY_NVN2_HEADER, ZLIB_HEADERS as ZLIB_HEADERS,
                           _PAKS as _PAKS, _ue3_compact_template as _ue3_compact_template, anvil_nvn2_shaders,
                           anvil_shaders, arh_entries as arh_entries, arh_jobs, arh_shaders, frostbite_jobs,
                           frostbite_shaders, fzlc_shaders, hcps_shaders as hcps_shaders, lz4_sequence_length as lz4_sequence_length,
                           monolith_cmp_data as monolith_cmp_data, monolith_shaders,
                           rdhs_nvn2_payload as rdhs_nvn2_payload, rdhs_nvn2_shaders as rdhs_nvn2_shaders,
                           rdhs_shaders, rdhs_switch2_shaders as rdhs_switch2_shaders, retro_main_forms,
                           rfrm_chunk as rfrm_chunk, rfrm_chunks as rfrm_chunks, rfrm_order as rfrm_order,
                           rfrm_shaders, slct_shaders, snowdrop_lz4_block as snowdrop_lz4_block,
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
                           LIQUID_SHADER_MAGIC as LIQUID_SHADER_MAGIC, LSPK, METALTECH_MT, MTARC, MTSPK as MTSPK, NSGZ,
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
                           bshd_shaders as bshd_shaders, civbsf_shaders, cpck_shaders, d3cpk_jobs, d3cpk_shaders,
                           datnx_jobs, datnx_shaders, dcx_bnd4_shaders, diesel_jobs, fb_field, fb_refs, fb_root,
                           fb_vec, fxp_shaders as fxp_shaders, gdat_shaders, gfpak_members,
                           godot_cache_shaders as godot_cache_shaders, godot_pck_shaders, gust_gz,
                           haxe_b64_decode as haxe_b64_decode, heaps_pak_files, heaps_shaders, hvp_shaders,
                           idcl_jobs, idcl_shaders, idrk_data as idrk_data, idrk_entries as idrk_entries, idrk_jobs,
                           idrk_shaders, idtech_res_jobs, idtech_res_shaders, is_ktgl_lnk, is_shadercache_nx,
                           kha_shaders, kt_gz, ktgl_databin_shaders, ktgl_lnk_inflate as ktgl_lnk_inflate,
                           ktgl_lnk_shaders, ktgl_zl, liquid_index as liquid_index, liquid_names as liquid_names,
                           liquid_shaders, local_zip_member as local_zip_member, lspk_jobs, lspk_shaders,
                           metaltech_mt_index as metaltech_mt_index, metaltech_mt_jobs, metaltech_mt_shaders,
                           mtarc_members as mtarc_members, mtarc_shaders, mtspk_headed as mtspk_headed,
                           mtspk_headed_shaders as mtspk_headed_shaders, mtspk_shaders as mtspk_shaders, nsgz_shaders, octane_shader,
                           open_zip, pak2_resource_head as pak2_resource_head, pak2_shaders, pdat_jobs, pdat_shaders,
                           pfx_shaders as pfx_shaders, ppkg_shaders, saber_sdc_blocks as saber_sdc_blocks,
                           saber_sdc_kind as saber_sdc_kind, saber_sdc_shaders, shadercache_nx,
                           shadercache_nx_framing as shadercache_nx_framing, spelunky_shaders, ttarch2_shaders,
                           ttcz_chunks as ttcz_chunks, ttcz_inflate as ttcz_inflate, ttdat_jobs,
                           ttdat_programs as ttdat_programs, ttdat_shaders, undcx as undcx, vc_jobs, vc_oodle,
                           vfs2_shaders, vfs_pack as vfs_pack, viper_shader, viper_zip_member as viper_zip_member,
                           zip_member)
from split.glslc import (ADJACENT_NVN_HEADERS, ADJACENT_NVN_MAGICS as ADJACENT_NVN_MAGICS, CGSB, DBX,
                         DBX_BLOB_HEAD as DBX_BLOB_HEAD, DBX_ENTRY as DBX_ENTRY, DBX_UNIFORM as DBX_UNIFORM,
                         GLSLC_MAGIC, HBH1, NEEDLE, NEEDLE_RECORD as NEEDLE_RECORD, NNDXDHSC,
                         NNDXDHSC_STAGE as NNDXDHSC_STAGE, RENDERDRAGON_GRAPHICS as RENDERDRAGON_GRAPHICS,
                         RENDERDRAGON_MATERIAL as RENDERDRAGON_MATERIAL, RGXD, SHAD_CHUNK as SHAD_CHUNK,
                         _read_exact_pipe as _read_exact_pipe, adjacent_shader as adjacent_shader, adrp_targets as adrp_targets,
                         cgsb_scan, cgsb_shader as cgsb_shader, dbx_shaders, dxlib_glsl_shaders,
                         glslc_layout, glslc_program as glslc_program, glslc_section as glslc_section,
                         glslc_shaders as glslc_shaders, glslc_stage as glslc_stage, glslcobj_shaders,
                         hbh1_shader, length_prefixed_code, mshd_shaders, needle_shaders, nndxdhsc_shader,
                         noire_vfp_shaders as noire_vfp_shaders, noire_wad_shaders, nvn_loose, nvn_loose_spans,
                         parc_shaders, raw_shaders, referenced_shader_copy as referenced_shader_copy,
                         rel_targets as rel_targets, renderdragon_nvn_material, rgxd_shaders,
                         shad_record as shad_record, shad_shaders, ycd_shaders)
from split.mgfx import (LZX_BASE as LZX_BASE, LZX_EXTRA as LZX_EXTRA, LzxError as LzxError,
                        LzxState as LzxState, MGFX, XNB_EXTENSIONS, _Rd as _Rd, _lzx_table as _lzx_table,
                        _xnb_has_effect_reader as _xnb_has_effect_reader, _xnb_varint as _xnb_varint,
                        deflated_xnb_effect, mgfx_effect as mgfx_effect, mgfx_shaders, xnb_decompress)
from split.nvn import (BAHS_VAR as BAHS_VAR, NVNSH, NXSH_RE, NXSH_STAGES as NXSH_STAGES, PACX402,
                       PACX4_ROOTS, PG_STAGES as PG_STAGES, PHYRE_STAGE_CLS as PHYRE_STAGE_CLS, SCNE, SHARC,
                       SUMO_MUX, SUMO_NX, TFXO as TFXO, bahs_binary_records as bahs_binary_records,
                       bahs_shaders, bahs_variations as bahs_variations, bea_members, bnsh_shaders,
                       contiguous_shaders as contiguous_shaders, glacier_embedded, ndsr_shaders, ndve_shaders, nxsh_embedded,
                       nxsh_shader, nxsd_shaders, pacx402_outer as pacx402_outer, pacx4_parts,
                       pacx4_unchunk as pacx4_unchunk, pg_shader, pg_sized_shader, pgdat_members,
                       phyre_cluster_shaders as phyre_cluster_shaders, phyre_shaders, roul_shaders,
                       roulibr_networks, roulibr_table as roulibr_table, sarc_members, sead_prim_nvn1,
                       sead_prim_shaders, sharc_shaders, shn_shaders, sumo_members as sumo_members,
                       sumo_program as sumo_program, sumo_shaders, tfxo_shaders as tfxo_shaders, tfxo_streams,
                       var_pairs)
from split.records import (MODS_SOURCE, SINGLE_STAGE as SINGLE_STAGE, STAGE_NAME, STAGES as STAGES, SpoolRef,
                           _load_payload as _load_payload, _spool_close as _spool_close,
                           _spool_digest as _spool_digest, _spool_put as _spool_put, group as group,
                           key_ctl as key_ctl, merge_keys, pixel_input_cover as pixel_input_cover,
                           same_shader as same_shader, separable_pairs, skey, uniq_keys, unreadable_why,
                           write_packages)

GAME = _game.load()   # the current game profile (DM_GAME, required): source group rules and the table header note
GROUPS, NOTE = GAME.pairs('shader_groups'), GAME.get('shader_note')
KEY_SKIP = tuple(int(x, 0) for x in GAME.get('shader_key_skip', '0+0').split('+'))   # control bytes the keys hash as zeros (key_ctl); dm/games/game.py checks the form
_rec.configure_profile(GROUPS, KEY_SKIP)
# The sources are what the game files hold, with no profile switch: GLSLC outputs in main (glslc_shaders), the outputs the game compiles at run time when a capture is there (DM_GLSLC_CAPTURE,
# hle_glslc.c), the shader code archives of Unreal paks once decoded on the Mac (uepak.py, DM_OODLE_JOB, hle_oodle.c); the NSP script decides from the files which of the last two to make


def kt_shaders(d, label, out):
    """Three Houses' KTGL keeps its shaders in SPKG packages (patch*/nx/shader/*.spkg, and 132 entries of DATA1.bin), each holding G2S containers ('_S2G3000', as in Age of Calamity) of GLSLC outputs,
    and in '_SPK4100' packages without G2S (DATA1.bin entry 549, the post effects: 27 outputs); map and model archives in DATA1.bin carry packages of their own. So every inflated file or entry is
    searched for GLSLC outputs, and its SARC archives (the Nintendo layouts, 2D UI) for BNSH, as everywhere else"""
    z = kt_gz(d)
    if z is not None: d = z
    if b'\x91\x68\x86\x19' in d: out.extend(_glslc.glslc_shaders(d, label, need=False))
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
            elif comp == 'OodleKraken': d = _comp.oodle(c, usz)
            elif comp == 'ZStandard': d = zstd_mod().decompress(c)
            else: red(f'/{rel}/{name}: compression {comp!r} is not known')
            if len(d) != usz: red(f'/{rel}/{name}: {len(d)} bytes decoded, the entry says {usz}')
            scan_blob(d, f'/{rel}/{name}', out)

RPF6 = b'RPF6'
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
        if not found: found = _glslc.glslc_shaders(m, lb, need=False)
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
            if not found: found = _glslc.glslc_shaders(b, f'{label}/{name}', need=False)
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
        if not found and GLSLC_MAGIC in m: found = _glslc.glslc_shaders(m, where, need=False)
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
        asset = unity_asset(d) if _eng.COMMON is not None else None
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
            if len(out) == n and d[:4] != b'MSHD' and GLSLC_MAGIC in d: out.extend(_glslc.glslc_shaders(d, label, need=False))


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
        if len(out) == before and m[:4] == GLSLC_MAGIC: out.extend(_glslc.glslc_shaders(m, entry_label, need=False))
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
            if len(out) == before and m[:4] == GLSLC_MAGIC: out.extend(_glslc.glslc_shaders(m, entry_label, need=False))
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
        st = _glslc.glslc_stage(ctl, code)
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
                    st = _glslc.glslc_stage(ctl, cd)
                    if not st or check(label, st, ctl, cd): found = None; break
                    found.append((f'{label}#NLG{v}:{c}@{i * n:#x}', st, ctl, cd)); p += ln; i += 1
                if found: out.extend(found); break
            else: red(f'{label}: variant {v} section {c} holds control sections, but no section of the variant holds their code areas in order')

NLG4_DICT, NLG4_PATCH = b'\x04\x04', b'\x04\x05'
NLG4_GROUP = [(1, 1), (2, 2), (1, 3), (2, 4)]   # (kind, number) of a shader's four entries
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
        st = _glslc.glslc_stage(ctl, code); why = 'no stage' if not st else check(label, st, ctl, code)
        if why: red(f'{label}: program {i} of the shader table{" (patched)" if patch else ""}: {why}')
        out.append((f'{label}#NLG4{"p" if patch else ""}:{i}', st, ctl, code))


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


FORGE, FORGE_DATA = b'scimitar\0', bytes.fromhex('33aafb5799fa0410')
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


def forge_shaders(path, rel, ver, ents, out):
    """Decode a range of Anvil / Scimitar forge entries. V27 stores BNSH in LZO1X blocks. V28 stores GPUCODEONLY records, v42 stores NVN2 records, and v25/v31 store adjacent control / code pairs, using Oodle."""
    import forge
    from romfs import mmap
    with open(path, 'rb') as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as d:
        if ver == forge.ANVIL_V42_VERSION:
            for off, size, fid in ents:
                label = f'/{rel}#{fid:x}'
                try: blobs = forge.read(d, off, size, _comp.oodle, label, version=ver)
                except ValueError as e: red(str(e))
                for b in blobs:
                    if ANVIL_NVN2 in b: out += anvil_nvn2_shaders(b, label)
        elif ver in forge.ANVIL_VERSIONS:
            for off, size, fid in ents:
                label = f'/{rel}#{fid:x}'
                try: blobs = forge.read(d, off, size, _comp.oodle, label, version=ver)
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
                try: blobs = forge.read(d, off, size, _comp.oodle, label, version=ver)
                except ValueError as e: red(str(e))
                for b in blobs:
                    found, bad = forge.nvn_shaders(b)
                    for c, why in bad: print(f'[RED] {label}@{c:#x}: {why}; left out', flush=True)
                    for c, ctl, code in found:
                        st = _glslc.glslc_stage(ctl, code)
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
            if len(out) == n and b'\x91\x68\x86\x19' in b: out.extend(_glslc.glslc_shaders(b, label, need=False))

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
                if comp == 3: data = _comp.oodle(d[st:st + sz], n)
                elif sz == n: data = d[st:st + sz]
                else: red(f'/{rel}#{name}: file {k} has compression {comp} ({sz} → {n} bytes), which is not known')
                scan_blob(data, f'/{rel}#{name}#{struct.unpack_from("<Q", d, hs[0] + 8 * k)[0]:016x}', out)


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
        d = _comp.yaz0(d, label)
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
    if _nvn.roulibr_table(d): out.extend(roulibr_networks(d, 0, label, 'ROULIBR')); return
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
            if shaders := _glslc.glslc_shaders(d, label, need=False): out.extend(shaders); return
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

SMASH_ARC = struct.pack('<Q', 0xABCDEF9876543210)   # smash_arc.MAGIC (scan_file reads only the first bytes, without importing the reader)


def main_imports(img):   # the names main imports (its dynamic symbols)
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../tools')); import nso_syms
    return {s for s, defined, _ in nso_syms.dynsyms(img) if not defined}

def glslc_module(exefs):   # a module of the profile's that defines glslcCompile, beside main in its ExeFS (profile_guess.py build_sources); None: main's import is never bound
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../tools')); import nso_syms
    for m in GAME.words('modules', 'main'):
        p = os.path.join(exefs, m)
        if m != 'main' and os.path.exists(p) and any(s == 'glslcCompile' and defined for s, defined, _ in nso_syms.dynsyms(nso_image(p))): return m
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


GENERIC_READ_MAX = 16 << 20   # scan_file_in's generic path maps a larger raw file and scans its embedded signatures in one chunked pass
SCAN_CHUNK = 16 << 20
GENERIC_NEEDLES = (b'BNSH\0\0\0\0', b'BAHS', GLSLC_MAGIC, MGFX, NEEDLE, SUMO_NX, NVNSH, NSGZ)   # the signatures scan_file_in looks for anywhere in a file
GENERIC_EMBEDDED = (SLCT_MAGIC, NSGZ, b'BNSH\0\0\0\0', NEEDLE, SUMO_NX, NVNSH, GLSLC_MAGIC)


class GenericHits:
    __slots__ = ('offsets', 'nxsh', 'has_ctl', 'has_mgfx')
    def __init__(self, offsets: dict[bytes, list[int]], nxsh: list[int], has_ctl: bool, has_mgfx: bool):
        self.offsets, self.nxsh, self.has_ctl, self.has_mgfx = offsets, nxsh, has_ctl, has_mgfx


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
            d = _comp.whole(d); found = keen_pak_shaders(d, '/' + rel)
            if found: return rel, uniq_keys(found), var_pairs(found), trees
        if d[:4] in (b'SHN!', EMZ, HBH1, CPCK) or d[:8] in (CIVBSF, NNDXDHSC) or (d[:4] == ANVIL_SBIN and d[4:8] == b'\x71\0\0\0'):
            scan_blob(_comp.whole(d), '/' + rel, found)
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
            scan_blob(_comp.whole(d), '/' + rel, found)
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
            hits = scan_generic_hits(f)
            if hits is None: return rel, {}, set(), {}
        elif not any(n in d for n in GENERIC_NEEDLES): return rel, {}, set(), {}
        if hits is None: scan_blob(d, '/' + rel, found)
        else: scan_blob(d, '/' + rel, found, hits=hits)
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

def nso_image(path):   # an NSO's image (dm/tools/nso.py); nso.Error (a ValueError) on a damaged file
    import nso
    with open(path, 'rb') as f: return bytes(nso.load(f.read(), path).image)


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
    common = unity_common_strings(nso_image(main_v[0])) if main_v else None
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
                scan_blob(open(n, 'rb').read(), f'main/{os.path.basename(n)}', found)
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
