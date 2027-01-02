"""Layer 5 file dispatcher, job planner, pool runner, and source/mod discovery."""
import concurrent.futures as cf
import json
import re
import struct
import sys
import time
import zlib
from contextlib import ExitStack

from decomp import ZSTD_MAGIC
import diesel_bundle
from halley_pack import MAGIC as HALLEY_PACK, shader_members as halley_shader_members
from simp_pack import MAGIC as SIMP_PACK, shader_stages as simp_shader_stages
from romfs import open, os
from shader_binary import CTL_MAGIC, GFX_MAGIC, UE3_TAG, check, nvn2_ctl, red, ue3_package
from split import (blob as _blob, compression as _comp, containers as _cont, engines as _eng,
                   glslc as _glslc, nvn as _nvn, records as _rec)
from split.blob import GENERIC_NEEDLES
from split.compression import EMZ, LZ4_FRAME_MAGIC, ungzip, unsized, unzs, zs_dicts
from split.containers import (ANVIL_FORGE, BNS_DAT, CASC, CPK, CRA, EA_ARCHIVE, FALCOM_PKA, KIT, MDB1, NLG_DICT,
                              PKZL, RPF6, SHIFT_PKH, SMASH_ARC, UBIART_IPK, VU_APF, apf_shaders, bns_dat_jobs,
                              bns_dat_shaders, casc_jobs, casc_shaders, cpk_jobs, cpk_shaders, cra_jobs, cra_shaders,
                              d11_pack_shaders, ea_jobs, falcom_pka_index, falcom_pka_jobs, falcom_pka_shaders,
                              falcom_pkg, falcom_pkg_shaders, forge_jobs, forge_shaders, ipk_shaders, keen_pak_shaders,
                              kit_jobs, kt_shaders, linkdata_jobs, linkdata_shaders, mvgl_jobs, mvgl_shaders, pkz_jobs,
                              pkz_shaders, rpf_jobs, rpf_shaders, shift_pkh_index, shift_pkh_jobs, shift_pkh_shaders,
                              smash_arc_jobs, smash_arc_shaders, trinity_shaders, trpfs_jobs, version_archive_jobs,
                              zip_jobs, zip_shaders)
from split.engines import (ANVIL_CODE, ANVIL_SBIN, DeferredUnity, FB_CAS, FZLC, RDHS, RDHS_MATERIAL, RDHS_STATIC,
                           RDHS_SWITCH2, RFRM, SNOWDROP_TOC, UE_IO, UE_LEGACY, arh_jobs, arh_shaders, frostbite_jobs,
                           frostbite_shaders, fzlc_shaders, rdhs_nvn2_shaders, rdhs_shaders, rdhs_switch2_shaders,
                           rfrm_shaders, snowdrop_sdf_jobs, snowdrop_sdf_shaders, snowdrop_shaders, ue3_body,
                           ue3_shaders, ue3_shared_cache, ue_io_shaders, ue_legacy_jobs, unity_asset)
from split.formats import (BIGANT_BLOB, BND2, BPAK_SHADER, BSA105, CIVBSF, CPCK, D3CPK, DATNX, DCX, GFPAK, GODOT_PCK3,
                           HEAPS_CACHE, HVP6, IDRK, KTGL_DATABIN, LIQUID_ARC, LSPK, METALTECH_MT, MTARC, OCTANE_ZIP,
                           ONEPACK, PAK2, PDAT, PDRK, PPKG2, SPKG, TTCN, TTCZ, TTDAT, VC_ZIP, VFS2, VZIP, ZIP,
                           bdt_jobs, bdt_shaders, bigant_blob_shaders, bigant_blobset_jobs, bnd2_shaders, bpak_shaders,
                           bsa_shaders, d3cpk_jobs, d3cpk_shaders, datnx_jobs, datnx_shaders, dcx_bnd4_shaders,
                           diesel_jobs, gdat_shaders, gfpak_members, godot_pck_shaders, gust_gz, heaps_pak_files,
                           heaps_shaders, hvp_shaders, idcl_jobs, idcl_shaders, idrk_jobs, idrk_shaders,
                           idtech_res_jobs, idtech_res_shaders, is_ktgl_lnk, is_shadercache_nx, ktgl_databin_shaders,
                           ktgl_lnk_shaders, ktgl_zl, liquid_index, liquid_shaders, lspk_jobs, lspk_shaders,
                           metaltech_mt_jobs, metaltech_mt_shaders, mtarc_shaders, pak2_shaders, pdat_jobs,
                           pdat_shaders, ppkg_shaders, shadercache_nx, ttarch2_shaders, ttdat_jobs, ttdat_shaders,
                           vc_jobs, vc_oodle, vfs2_shaders)
from split.glslc import (ADJACENT_NVN_HEADERS, DBX, GLSLC_MAGIC, HBH1, NNDXDHSC, RENDERDRAGON_MATERIAL, dbx_shaders,
                         glslc_layout, glslcobj_shaders, length_prefixed_code, noire_wad_shaders, nvn_loose_spans,
                         parc_shaders, renderdragon_nvn_material, ycd_shaders)
from split.mgfx import deflated_xnb_effect, mgfx_shaders, xnb_decompress
from split.nvn import (PACX402, PACX4_ROOTS, SCNE, SHARC, SUMO_MUX, bea_members, bnsh_shaders, nxsd_shaders,
                       phyre_shaders, sead_prim_nvn1, sharc_shaders, var_pairs)
from split.records import SpoolRef, uniq_keys, unreadable_why
import uepak
from vfs3 import HEADER as VFS3, shader_members as vfs3_shader_members
import visual_concepts


TARGET_NVN2: bool | None = None   # whether the target program's SDK is Switch 2 (True = Ounce/NVN2, False = NX/NVN1, None = unknown)


def configure_target(target_nvn2: bool | None) -> None:
    """Set process-local target shader architecture (True = Ounce/NVN2, False = NX/NVN1, None = unknown)."""
    global TARGET_NVN2
    TARGET_NVN2 = target_nvn2


def main_imports(img):   # the names main imports (its dynamic symbols)
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '../../../tools')); import nso_syms
    return {s for s, defined, _ in nso_syms.dynsyms(img) if not defined}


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
    if head[:4] == SIMP_PACK and head[4:8] == b'\x01\0\0\0':
        with open(path, 'rb') as f:
            found.extend(simp_shader_stages(f, '/' + rel))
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
                if not line or line.startswith(('#', 'package\t')): continue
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
