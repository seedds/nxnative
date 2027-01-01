#!/usr/bin/env python3
# Offline NVN / NVN2 shader splitter: scans RomFS and ExeFS main (plus updates, DLC, mods and GLSLC play captures) into
# the package directory, shader_map.tsv, shader_facts.tsv, shader_pairs.tsv, pso_pairs.tsv, geo_pairs.tsv and mesh_pairs.tsv
# consumed by dmsh_build.py. The readers, codecs, recursive scanner and file dispatcher live in the layered dm/gfx/tools/split/
# subpackage (L0 records/compression -> L1a glslc -> L1b nvn/mgfx -> L2 engines/formats -> L3 blob -> L4 containers -> L5 scan).
#
# Usage: shader_split.py <RomFS dir> <ExeFS main> <output package dir> <output map> <output answer table>
#        [<output pair table> [<output pipeline pair table> [<DLC RomFS dirs, comma-separated> [<play capture file list, JSON>]]]]
#   Environment: J=concurrency (default 8).
#   With an update: give RomFS and main as comma-separated lists (base game first); the output is the union of both versions.
#   Prefix arguments with --json-paths to pass RomFS, main and DLC path lists as JSON arrays (including paths with commas).
import collections as collections, concurrent.futures as cf, hashlib, json, os, shutil, struct, subprocess as subprocess, sys, zlib as zlib
from contextlib import ExitStack
from multiprocessing.util import Finalize
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '../../tools'))
from decomp import ZSTD_MAGIC as ZSTD_MAGIC, zs_dict_id as zs_dict_id
from romfs import os, open, is_image, reuse_descriptors
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../games')); import game as _game
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import uepak, visual_concepts
from shader_binary import (CS_MAGIC as CS_MAGIC, CTL_MAGIC as CTL_MAGIC, GFX_MAGIC as GFX_MAGIC,
                           NVN2_KEY_CTL as NVN2_KEY_CTL, UE3_TAG as UE3_TAG, check as check, ctl_len as ctl_len,
                           nvn2_ctl, nvn2_stage as nvn2_stage, red, span as span,
                           ue3_chunk_start as ue3_chunk_start, ue3_package as ue3_package, zstd_mod as zstd_mod)
from split import (blob as _blob, compression as _comp, containers as _cont, engines as _eng,   # noqa: F401
                   formats as _fmt, glslc as _glslc, nvn as _nvn, records as _rec, scan as _scan)   # noqa: F401
from split.blob import (GENERIC_EMBEDDED as GENERIC_EMBEDDED, GENERIC_NEEDLES as GENERIC_NEEDLES,
                        GENERIC_READ_MAX as GENERIC_READ_MAX, GenericHits as GenericHits, SCAN_CHUNK as SCAN_CHUNK,
                        scan_blob as scan_blob, scan_generic_hits as scan_generic_hits)
from split.compression import (EMZ as EMZ, GZIP_FLOOR as GZIP_FLOOR, LZ4_FRAME_MAGIC as LZ4_FRAME_MAGIC, NEST as NEST,
                               NSGZ_MAX as NSGZ_MAX, YAZ0_RATIO as YAZ0_RATIO, YAZ0_REF as YAZ0_REF,
                               YAZ0_RUNS as YAZ0_RUNS, ZLIB_HEAD as ZLIB_HEAD, _zlib_header as _zlib_header,
                               aplib_decompress as aplib_decompress, cry_lzss as cry_lzss, emz_decode as emz_decode,
                               frame_size as frame_size, inflate_exact as inflate_exact, nested_zstd as nested_zstd,
                               nso_image as nso_image, oodle as oodle, oodle_ask as oodle_ask, oodle_red as oodle_red,
                               oodle_said as oodle_said, oodle_stop as oodle_stop, oodle_supposed as oodle_supposed,
                               retro_lzss8 as retro_lzss8, ungzip as ungzip, unsized as unsized, unzs as unzs,
                               unzs_dict as unzs_dict, whole as whole, yaz0 as yaz0, yaz0_native as yaz0_native,
                               zs_dicts, zstd_frame_len as zstd_frame_len)
from split.containers import (ANVIL_FORGE as ANVIL_FORGE, APF_HEADER as APF_HEADER, BNS_DAT as BNS_DAT, CASC as CASC,
                              CPK as CPK, CRA as CRA, EA_ARCHIVE as EA_ARCHIVE, FALCOM_PKA as FALCOM_PKA,
                              FALCOM_SKIP_EXT as FALCOM_SKIP_EXT, FORGE as FORGE, FORGE_DATA as FORGE_DATA,
                              KIT as KIT, MDB1 as MDB1, NLG4_DICT as NLG4_DICT, NLG4_GROUP as NLG4_GROUP,
                              NLG4_PATCH as NLG4_PATCH, NLG_DICT as NLG_DICT, PKZL as PKZL, RPF6 as RPF6,
                              SHIFT_PKH as SHIFT_PKH, SHIFT_PKH_SKIP as SHIFT_PKH_SKIP, SMASH_ARC as SMASH_ARC,
                              UBIART_IPK as UBIART_IPK, VU_APF as VU_APF, _bns_dat_ent as _bns_dat_ent,
                              _bns_dat_name as _bns_dat_name, apf_decompress as apf_decompress,
                              apf_entries as apf_entries, apf_shaders as apf_shaders, apf_shaders_f as apf_shaders_f,
                              bns_dat_jobs as bns_dat_jobs, bns_dat_shaders as bns_dat_shaders, boot_nros,
                              casc_jobs as casc_jobs, casc_shaders as casc_shaders, cpk_jobs as cpk_jobs,
                              cpk_shaders as cpk_shaders, cra_jobs as cra_jobs, cra_shaders as cra_shaders,
                              d11_pack_shaders as d11_pack_shaders, ea_jobs as ea_jobs,
                              falcom_decompress as falcom_decompress, falcom_pka_index as falcom_pka_index,
                              falcom_pka_jobs as falcom_pka_jobs, falcom_pka_shaders as falcom_pka_shaders,
                              falcom_pkg as falcom_pkg, falcom_pkg_shaders as falcom_pkg_shaders,
                              fnv1a32 as fnv1a32, forge_entries as forge_entries, forge_jobs as forge_jobs,
                              forge_shaders as forge_shaders, ipk_shaders as ipk_shaders,
                              keen_pak_shaders, kit_jobs as kit_jobs, kt_shaders as kt_shaders,
                              linkdata_index as linkdata_index, linkdata_jobs as linkdata_jobs,
                              linkdata_shaders as linkdata_shaders, mvgl_jobs as mvgl_jobs,
                              mvgl_shaders as mvgl_shaders, mvgl_stem as mvgl_stem, nlg1_shaders as nlg1_shaders,
                              nlg4_place as nlg4_place, nlg4_programs as nlg4_programs, nlg4_shaders as nlg4_shaders,
                              nlg4_unzs as nlg4_unzs, nlg_dict as nlg_dict, nlg_hsog as nlg_hsog,
                              nlg_patch_section as nlg_patch_section, nlg_shaders as nlg_shaders, nlg_walk as nlg_walk,
                              pkz_entries as pkz_entries, pkz_jobs as pkz_jobs, pkz_shaders as pkz_shaders,
                              rpf_jobs as rpf_jobs, rpf_shaders as rpf_shaders, shift_pkh_index as shift_pkh_index,
                              shift_pkh_jobs as shift_pkh_jobs, shift_pkh_shaders as shift_pkh_shaders,
                              smash_arc_jobs as smash_arc_jobs, smash_arc_shaders as smash_arc_shaders,
                              trinity_shaders as trinity_shaders, trpfs_jobs as trpfs_jobs,
                              version_archive_jobs as version_archive_jobs, zip_jobs as zip_jobs,
                              zip_shaders as zip_shaders)
from split.engines import (ANVIL_CODE as ANVIL_CODE, ANVIL_NVN2 as ANVIL_NVN2, ANVIL_SBIN as ANVIL_SBIN,
                           DeferredUnity, FB_CAS as FB_CAS, FZLC as FZLC, NVN2 as NVN2, NV_STAGES as NV_STAGES,
                           RDHS as RDHS, RDHS_MATERIAL as RDHS_MATERIAL, RDHS_STATIC as RDHS_STATIC,
                           RDHS_SWITCH2 as RDHS_SWITCH2, RFRM as RFRM, SLCT_MAGIC as SLCT_MAGIC,
                           SNOWDROP_BLOCK as SNOWDROP_BLOCK, SNOWDROP_CACHE as SNOWDROP_CACHE,
                           SNOWDROP_LZ4_HEADER as SNOWDROP_LZ4_HEADER, SNOWDROP_LZ4_MAGIC as SNOWDROP_LZ4_MAGIC,
                           SNOWDROP_NVN2 as SNOWDROP_NVN2, SNOWDROP_RECORD as SNOWDROP_RECORD,
                           SNOWDROP_TOC as SNOWDROP_TOC, SNVN as SNVN, SNVN_STREAM as SNVN_STREAM,
                           UE3_COMPACT_CTL as UE3_COMPACT_CTL, UE3_COMPACT_CTL_LEN as UE3_COMPACT_CTL_LEN,
                           UE3_COMPACT_HDR_LEN as UE3_COMPACT_HDR_LEN, UE3_COMPACT_RE as UE3_COMPACT_RE,
                           UE3_DNBC_CACHE as UE3_DNBC_CACHE, UE3_LZ4_PACKAGE as UE3_LZ4_PACKAGE,
                           UE3_LZ4_VERSION as UE3_LZ4_VERSION, UE_IO as UE_IO, UE_LEGACY as UE_LEGACY,
                           UE_RT_TAG as UE_RT_TAG, UE_SAGE_FREQ_UE4_MESH as UE_SAGE_FREQ_UE4_MESH,
                           UE_SAGE_FREQ_UE5 as UE_SAGE_FREQ_UE5, UE_TAG as UE_TAG,
                           UNITY_NVN2_HEADER as UNITY_NVN2_HEADER, ZLIB_HEADERS as ZLIB_HEADERS, _PAKS as _PAKS,
                           _ue3_compact_template as _ue3_compact_template, anvil_nvn2_shaders as anvil_nvn2_shaders,
                           anvil_shaders as anvil_shaders, arh_entries as arh_entries, arh_jobs as arh_jobs,
                           arh_shaders as arh_shaders, frostbite_jobs as frostbite_jobs,
                           frostbite_shaders as frostbite_shaders, fzlc_shaders as fzlc_shaders,
                           hcps_shaders as hcps_shaders, lz4_sequence_length as lz4_sequence_length,
                           monolith_cmp_data as monolith_cmp_data, monolith_shaders as monolith_shaders,
                           rdhs_nvn2_payload as rdhs_nvn2_payload, rdhs_nvn2_shaders as rdhs_nvn2_shaders,
                           rdhs_shaders as rdhs_shaders, rdhs_switch2_shaders as rdhs_switch2_shaders,
                           retro_main_forms, rfrm_chunk as rfrm_chunk, rfrm_chunks as rfrm_chunks,
                           rfrm_order as rfrm_order, rfrm_shaders as rfrm_shaders, slct_shaders as slct_shaders,
                           snowdrop_lz4_block as snowdrop_lz4_block, snowdrop_lz4_shaders as snowdrop_lz4_shaders,
                           snowdrop_objects as snowdrop_objects, snowdrop_sdf_jobs as snowdrop_sdf_jobs,
                           snowdrop_sdf_shaders as snowdrop_sdf_shaders, snowdrop_sdf_toc as snowdrop_sdf_toc,
                           snowdrop_shaders as snowdrop_shaders, snowdrop_wrapped as snowdrop_wrapped,
                           snowdrop_zlib as snowdrop_zlib, snvn_records as snvn_records, snvn_shaders as snvn_shaders,
                           ue3_body as ue3_body, ue3_compact_build as ue3_compact_build,
                           ue3_compact_shaders as ue3_compact_shaders, ue3_dnbc_shaders as ue3_dnbc_shaders,
                           ue3_shaders as ue3_shaders, ue3_shared_buffers as ue3_shared_buffers,
                           ue3_shared_cache as ue3_shared_cache, ue3_shared_shaders as ue3_shared_shaders,
                           ue_inline_shaders as ue_inline_shaders, ue_io_shaders as ue_io_shaders,
                           ue_legacy_jobs as ue_legacy_jobs, ue_legacy_shaders as ue_legacy_shaders,
                           ue_packages as ue_packages, ue_shaders, unity_asset as unity_asset,
                           unity_code_blobs as unity_code_blobs, unity_common_strings,
                           unity_compute as unity_compute, unity_pass_pairs as unity_pass_pairs,
                           unity_program as unity_program, unity_shaders as unity_shaders,
                           unity_stages as unity_stages, unity_text_glslc as unity_text_glslc, xbc_data as xbc_data)
from split.formats import (BHD5 as BHD5, BIGANT_BLOB as BIGANT_BLOB, BIGANT_SHADERS_HASH as BIGANT_SHADERS_HASH,
                           BND2 as BND2, BND2_LAYOUTS as BND2_LAYOUTS, BND3 as BND3, BND4 as BND4,
                           BPAK_SHADER as BPAK_SHADER, BSA105 as BSA105, CIVBSF as CIVBSF, CPCK as CPCK,
                           D3CPK as D3CPK, DATNX as DATNX, DCX as DCX, FXP_RECORD as FXP_RECORD, G2S as G2S,
                           GFPAK as GFPAK, GODOT_NVN_VARIANT as GODOT_NVN_VARIANT, GODOT_PCK3 as GODOT_PCK3,
                           HAXE_B64_DEC as HAXE_B64_DEC, HEAPS_CACHE as HEAPS_CACHE, HVP6 as HVP6,
                           HVP_ENTRY as HVP_ENTRY, HVP_HEADER as HVP_HEADER, IDRK as IDRK, KHA_SHADER_MAGIC,
                           KHA_SHADER_RE as KHA_SHADER_RE, KTGL_DATABIN as KTGL_DATABIN,
                           KTGL_LNK_MAGICS as KTGL_LNK_MAGICS, KTGL_TDPACK as KTGL_TDPACK, LIQUID_ARC as LIQUID_ARC,
                           LIQUID_ENTRY as LIQUID_ENTRY, LIQUID_SHADER as LIQUID_SHADER,
                           LIQUID_SHADER_MAGIC as LIQUID_SHADER_MAGIC, LSPK as LSPK, METALTECH_MT as METALTECH_MT,
                           MTARC as MTARC, MTSPK as MTSPK, NSGZ as NSGZ, OCTANE_SHADER_EXTS as OCTANE_SHADER_EXTS,
                           OCTANE_ZIP as OCTANE_ZIP, ONEPACK as ONEPACK, PAK2 as PAK2, PAK2_ENTRY as PAK2_ENTRY,
                           PAK2_SHADER_MAX as PAK2_SHADER_MAX, PDAT as PDAT, PDAT_CTL as PDAT_CTL,
                           PDAT_PMAP as PDAT_PMAP, PDAT_SPAN as PDAT_SPAN, PDAT_ZSTD as PDAT_ZSTD, PDRK as PDRK,
                           PPKG2 as PPKG2, SPKG as SPKG, TTCN as TTCN, TTCZ as TTCZ, TTDAT as TTDAT, VC_ZIP as VC_ZIP,
                           VFS2 as VFS2, VFS2_MAX as VFS2_MAX, VIPER_CHUNK as VIPER_CHUNK, VIPER_GLSLC as VIPER_GLSLC,
                           VZIP as VZIP, ZIP as ZIP, ZSTD_FIRST_BLOCK as ZSTD_FIRST_BLOCK, _OodleZip as _OodleZip,
                           _VFS2_INV as _VFS2_INV, _idrk_header_valid as _idrk_header_valid,
                           _idrk_next_boundary as _idrk_next_boundary, _parse_oodle_zip as _parse_oodle_zip,
                           bdt_jobs as bdt_jobs, bdt_shaders as bdt_shaders, bhd5_entries as bhd5_entries,
                           bigant_blob_shaders as bigant_blob_shaders, bigant_blobset_jobs as bigant_blobset_jobs,
                           bigant_unchunk as bigant_unchunk, bl_shader_archive, bnd2_resources as bnd2_resources,
                           bnd2_shaders as bnd2_shaders, bnd3_members as bnd3_members, bnd4_members as bnd4_members,
                           bpak_shaders as bpak_shaders, bsa_shaders as bsa_shaders, bshd_shaders as bshd_shaders,
                           civbsf_shaders as civbsf_shaders, cpck_shaders as cpck_shaders, d3cpk_jobs as d3cpk_jobs,
                           d3cpk_shaders as d3cpk_shaders, datnx_jobs as datnx_jobs, datnx_shaders as datnx_shaders,
                           dcx_bnd4_shaders as dcx_bnd4_shaders, diesel_jobs as diesel_jobs, fb_field as fb_field,
                           fb_refs as fb_refs, fb_root as fb_root, fb_vec as fb_vec, fxp_shaders as fxp_shaders,
                           gdat_shaders as gdat_shaders, gfpak_members as gfpak_members,
                           godot_cache_shaders as godot_cache_shaders, godot_pck_shaders as godot_pck_shaders,
                           gust_gz as gust_gz, haxe_b64_decode as haxe_b64_decode, heaps_pak_files as heaps_pak_files,
                           heaps_shaders as heaps_shaders, hvp_shaders as hvp_shaders, idcl_jobs as idcl_jobs,
                           idcl_shaders as idcl_shaders, idrk_data as idrk_data, idrk_entries as idrk_entries,
                           idrk_jobs as idrk_jobs, idrk_shaders as idrk_shaders, idtech_res_jobs as idtech_res_jobs,
                           idtech_res_shaders as idtech_res_shaders, is_ktgl_lnk as is_ktgl_lnk,
                           is_shadercache_nx as is_shadercache_nx, kha_shaders, kt_gz as kt_gz,
                           ktgl_databin_shaders as ktgl_databin_shaders, ktgl_lnk_inflate as ktgl_lnk_inflate,
                           ktgl_lnk_shaders as ktgl_lnk_shaders, ktgl_zl as ktgl_zl, liquid_index as liquid_index,
                           liquid_names as liquid_names, liquid_shaders as liquid_shaders,
                           local_zip_member as local_zip_member, lspk_jobs as lspk_jobs, lspk_shaders as lspk_shaders,
                           metaltech_mt_index as metaltech_mt_index, metaltech_mt_jobs as metaltech_mt_jobs,
                           metaltech_mt_shaders as metaltech_mt_shaders, mtarc_members as mtarc_members,
                           mtarc_shaders as mtarc_shaders, mtspk_headed as mtspk_headed,
                           mtspk_headed_shaders as mtspk_headed_shaders, mtspk_shaders as mtspk_shaders,
                           nsgz_shaders as nsgz_shaders, octane_shader as octane_shader, open_zip as open_zip,
                           pak2_resource_head as pak2_resource_head, pak2_shaders as pak2_shaders,
                           pdat_jobs as pdat_jobs, pdat_shaders as pdat_shaders, pfx_shaders as pfx_shaders,
                           ppkg_shaders as ppkg_shaders, saber_sdc_blocks as saber_sdc_blocks,
                           saber_sdc_kind as saber_sdc_kind, saber_sdc_shaders as saber_sdc_shaders,
                           shadercache_nx as shadercache_nx, shadercache_nx_framing as shadercache_nx_framing,
                           spelunky_shaders, ttarch2_shaders as ttarch2_shaders, ttcz_chunks as ttcz_chunks,
                           ttcz_inflate as ttcz_inflate, ttdat_jobs as ttdat_jobs, ttdat_programs as ttdat_programs,
                           ttdat_shaders as ttdat_shaders, undcx as undcx, vc_jobs as vc_jobs, vc_oodle,
                           vfs2_shaders as vfs2_shaders, vfs_pack as vfs_pack, viper_shader as viper_shader,
                           viper_zip_member as viper_zip_member, zip_member as zip_member)
from split.glslc import (ADJACENT_NVN_HEADERS as ADJACENT_NVN_HEADERS, ADJACENT_NVN_MAGICS as ADJACENT_NVN_MAGICS,
                         CGSB, DBX as DBX, DBX_BLOB_HEAD as DBX_BLOB_HEAD, DBX_ENTRY as DBX_ENTRY,
                         DBX_UNIFORM as DBX_UNIFORM, GLSLC_MAGIC as GLSLC_MAGIC, HBH1 as HBH1, NEEDLE as NEEDLE,
                         NEEDLE_RECORD as NEEDLE_RECORD, NNDXDHSC as NNDXDHSC, NNDXDHSC_STAGE as NNDXDHSC_STAGE,
                         RENDERDRAGON_GRAPHICS as RENDERDRAGON_GRAPHICS, RENDERDRAGON_MATERIAL as RENDERDRAGON_MATERIAL,
                         RGXD, SHAD as SHAD, SHAD_CHUNK as SHAD_CHUNK, _read_exact_pipe as _read_exact_pipe,
                         adjacent_shader as adjacent_shader, adrp_targets as adrp_targets, cgsb_scan,
                         cgsb_shader as cgsb_shader, dbx_shaders as dbx_shaders, dxlib_glsl_shaders,
                         glslc_layout as glslc_layout, glslc_program as glslc_program, glslc_section as glslc_section,
                         glslc_shaders as glslc_shaders, glslc_stage as glslc_stage,
                         glslcobj_shaders as glslcobj_shaders, hbh1_shader as hbh1_shader,
                         length_prefixed_code as length_prefixed_code, mshd_shaders as mshd_shaders,
                         needle_shaders as needle_shaders, nndxdhsc_shader as nndxdhsc_shader,
                         noire_vfp_shaders as noire_vfp_shaders, noire_wad_shaders as noire_wad_shaders,
                         nvn_loose as nvn_loose, nvn_loose_spans as nvn_loose_spans, parc_shaders, raw_shaders,
                         referenced_shader_copy as referenced_shader_copy, rel_targets as rel_targets,
                         renderdragon_nvn_material as renderdragon_nvn_material, rgxd_shaders,
                         shad_record as shad_record, shad_shaders as shad_shaders, ycd_shaders as ycd_shaders)
from split.mgfx import (LZX_BASE as LZX_BASE, LZX_EXTRA as LZX_EXTRA, LzxError as LzxError, LzxState as LzxState,
                        MGFX as MGFX, XNB_EXTENSIONS as XNB_EXTENSIONS, _Rd as _Rd, _lzx_table as _lzx_table,
                        _xnb_has_effect_reader as _xnb_has_effect_reader, _xnb_varint as _xnb_varint,
                        deflated_xnb_effect as deflated_xnb_effect, mgfx_effect as mgfx_effect,
                        mgfx_shaders as mgfx_shaders, xnb_decompress as xnb_decompress)
from split.nvn import (BAHS_VAR as BAHS_VAR, NVNSH as NVNSH, NXSH_RE as NXSH_RE, NXSH_STAGES as NXSH_STAGES,
                       PACX402 as PACX402, PACX4_ROOTS as PACX4_ROOTS, PGDAT as PGDAT, PG_STAGES as PG_STAGES,
                       PHYRE_STAGE_CLS as PHYRE_STAGE_CLS, SCNE as SCNE, SHARC as SHARC, SUMO_MUX as SUMO_MUX,
                       SUMO_NX as SUMO_NX, TFXO as TFXO, bahs_binary_records as bahs_binary_records,
                       bahs_shaders as bahs_shaders, bahs_variations as bahs_variations, bea_members as bea_members,
                       bnsh_shaders as bnsh_shaders, contiguous_shaders as contiguous_shaders, glacier_embedded,
                       ndsr_shaders as ndsr_shaders, ndve_shaders as ndve_shaders, nxsh_embedded as nxsh_embedded,
                       nxsh_shader as nxsh_shader, nxsd_shaders as nxsd_shaders, pacx402_outer as pacx402_outer,
                       pacx4_parts as pacx4_parts, pacx4_unchunk as pacx4_unchunk, pg_shader as pg_shader,
                       pg_sized_shader as pg_sized_shader, pgdat_members as pgdat_members,
                       phyre_cluster_shaders as phyre_cluster_shaders, phyre_shaders as phyre_shaders,
                       roul_shaders as roul_shaders, roulibr_networks as roulibr_networks,
                       roulibr_table as roulibr_table, sarc_members as sarc_members, sead_prim_nvn1 as sead_prim_nvn1,
                       sead_prim_shaders as sead_prim_shaders, sharc_shaders as sharc_shaders,
                       shn_shaders as shn_shaders, sumo_members as sumo_members, sumo_program as sumo_program,
                       sumo_shaders as sumo_shaders, tfxo_shaders as tfxo_shaders, tfxo_streams, var_pairs)
from split.records import (MODS_SOURCE, SINGLE_STAGE as SINGLE_STAGE, STAGE_NAME, STAGES as STAGES,
                           SpoolRef as SpoolRef, _load_payload as _load_payload, _spool_close as _spool_close,
                           _spool_digest as _spool_digest, _spool_put as _spool_put, group as group, key_ctl as key_ctl,
                           merge_keys, pixel_input_cover as pixel_input_cover, same_shader as same_shader,
                           separable_pairs, skey as skey, uniq_keys, unreadable_why, write_packages)
from split.scan import (_filter_sibling_nvn2 as _filter_sibling_nvn2, _filter_target_nvn2 as _filter_target_nvn2,
                        file_heads, glslc_play, lost_files as lost_files, main_imports, mod_files, mod_unreal_archives,
                        mod_zs_dicts, plan_jobs, pooled, read_registered_sources, scan_batch as scan_batch, scan_file,
                        scan_file_in as scan_file_in, sdk_is_ounce as sdk_is_ounce, sdk_target_nvn2, source_files)

GAME = _game.load()   # the current game profile (DM_GAME, required): source group rules and the table header note
GROUPS, NOTE = GAME.pairs('shader_groups'), GAME.get('shader_note')
KEY_SKIP = tuple(int(x, 0) for x in GAME.get('shader_key_skip', '0+0').split('+'))   # control bytes the keys hash as zeros (key_ctl); dm/games/game.py checks the form
_rec.configure_profile(GROUPS, KEY_SKIP)
# The sources are what the game files hold, with no profile switch: GLSLC outputs in main (glslc_shaders), the outputs the game compiles at run time when a capture is there (DM_GLSLC_CAPTURE,
# hle_glslc.c), the shader code archives of Unreal paks once decoded on the Mac (uepak.py, DM_OODLE_JOB, hle_oodle.c); the NSP script decides from the files which of the last two to make


def _pool_init(common, trees, zdicts, roots, yaz0_ok=True, target_nvn2: bool | None = None, spool_dir: str | None = None):
    _scan.configure_target(target_nvn2)
    _eng.configure_unity(common, trees)
    _comp.configure_compression(zdicts, yaz0_ok=yaz0_ok)
    _rec.configure_spool(spool_dir)
    descriptors = ExitStack()
    descriptors.enter_context(reuse_descriptors(roots))
    Finalize(None, _rec._spool_close, exitpriority=1)
    Finalize(None, descriptors.close, exitpriority=0)   # also runs when a forked worker exits


def glslc_module(exefs):   # a module of the profile's that defines glslcCompile, beside main in its ExeFS (profile_guess.py build_sources); None: main's import is never bound
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../tools')); import nso_syms
    for m in GAME.words('modules', 'main'):
        p = os.path.join(exefs, m)
        if m != 'main' and os.path.exists(p) and any(s == 'glslcCompile' and defined for s, defined, _ in nso_syms.dynsyms(_comp.nso_image(p))): return m
    return None


def check_mods(romfs_v, main_v, mods_v, dlc_v=()):
    """Scan RomFS mod folders alone and print counts plus a content digest of their shaders (and any Unity files needing game bundle type trees).
    Lets build_ipa_from_nsp.py skip re-splitting when mods add no shaders or when only non-shader mod files change."""
    import tempfile
    mfiles = mod_files(mods_v)
    if not mfiles:
        print('mod shaders: 0; deferred: 0; unread: 0')
        return
    target_nvn2 = sdk_target_nvn2(main_v)
    _scan.configure_target(target_nvn2)
    zdicts = {k: v for r in romfs_v + dlc_v for k, v in zs_dicts(r).items()}
    mz, unread = mod_zs_dicts(mods_v)
    zdicts.update(mz)
    common = unity_common_strings(_comp.nso_image(main_v[0])) if main_v else None
    J = int(os.environ.get('J', '8'))
    roots = romfs_v + dlc_v + mods_v
    yaz0_ok = _comp._YAZ0_NATIVE and _comp.yaz0_native() is not None
    with tempfile.TemporaryDirectory() as spool_dir:
        with cf.ProcessPoolExecutor(J, initializer=_pool_init, initargs=(common, {}, zdicts, roots, yaz0_ok, target_nvn2, spool_dir)) as ex:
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
            with cf.ProcessPoolExecutor(J, initializer=_pool_init, initargs=(common, trees, zdicts, roots, yaz0_ok, target_nvn2, spool_dir)) as ex:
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


def main():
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
    target_nvn2 = sdk_target_nvn2(main_v)
    _scan.configure_target(target_nvn2)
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
        found += retro_main_forms(img, 'main' + ('@' + tag if tag else ''), nvn2=target_nvn2)   # Retro's startup material archive, LZSS in main (Donkey Kong Country: Tropical Freeze)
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
        if target_nvn2 is not None:
            found = [x for x in found if bool(nvn2_ctl(x[2])) == target_nvn2]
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
            if target_nvn2 is not None:
                found = [x for x in found if bool(nvn2_ctl(x[2])) == target_nvn2]
            results.append((f'{tag}/ue_shaders', uniq_keys(found, registered), var_pairs(found), {}))
    sib_roms = sibling_v if target_nvn2 else []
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
        with cf.ProcessPoolExecutor(J, initializer=_pool_init, initargs=(common, {}, zdicts, roots, yaz0_ok, target_nvn2, spool_dir)) as ex:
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
            with cf.ProcessPoolExecutor(J, initializer=_pool_init, initargs=(common, trees, zdicts, roots, yaz0_ok, target_nvn2, spool_dir)) as ex: again = list(ex.map(scan_file, defer))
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
