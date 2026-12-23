"""Metalhead PhyreEngine .mt / .mt.index raw-deflate and RYHP cluster shader reader."""
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'fuzz'))
import fuzz_shader_split as fixture

ss = fixture.ss


def raw_deflate(data: bytes) -> bytes:
    comp = zlib.compressobj(level=6, wbits=-15)
    return comp.compress(data) + comp.flush()


def make_headerless_cs():
    ctl = bytearray(fixture.VS[0])
    # Headerless Maxwell SASS compute code (no 0x30 graphics header, >= 8 bytes)
    code = b'\x00\x01\x02\x03\x04\x05\x06\x07' * 8
    struct.pack_into('<I', ctl, 0x704, len(code))
    return bytes(ctl), code


def build_ryhp_cluster(stage_lists):
    """Build a synthetic PhyreEngine NVN RYHP cluster.

    stage_lists: sequence of (class_name, obj_stride, [(ctl_raw, code), ...]).
    """
    strings = bytearray()
    cls_table = bytearray()
    for cname, stride, _ in stage_lists:
        name_off = len(strings)
        strings.extend(cname.encode('ascii') + b'\0')
        cls_ent = bytearray(36)
        struct.pack_into('<3I', cls_ent, 0, 0, stride, name_off)
        cls_table.extend(cls_ent)

    # PPackedNamespaceHeader: magic, unk, n_types, n_classes, n_members, str_sz, unk, unk
    ns_hdr = struct.pack('<8I', 0x01020304, 0, 0, len(stage_lists), 0, len(strings), 0, 0)
    ns_blob = ns_hdr + bytes(cls_table) + bytes(strings)

    ilist_table = bytearray()
    payload = bytearray()
    for idx, (_, stride, shaders) in enumerate(stage_lists, start=1):
        objs = bytearray()
        arr = bytearray()
        for ctl_raw, code in shaders:
            obj = bytearray(stride)
            struct.pack_into('<I', obj, 0, len(ctl_raw))
            struct.pack_into('<I', obj, 5, len(code))
            objs.extend(obj)
            arr.extend(ctl_raw)
            arr.extend(bytes((-len(ctl_raw)) & 15))
            arr.extend(code)
            arr.extend(bytes((-len(code)) & 15))
        tot_sz = len(objs) + len(arr)
        ent = bytearray(36)
        struct.pack_into('<5I', ent, 0, idx, len(shaders), tot_sz, len(objs), len(arr))
        ilist_table.extend(ent)
        payload.extend(objs)
        payload.extend(arr)

    hdr_sz = 0x5c
    hdr = bytearray(hdr_sz)
    struct.pack_into('<4s4I', hdr, 0, b'RYHP', hdr_sz, len(ns_blob), 0x4e564e20, len(stage_lists))
    return bytes(hdr) + ns_blob + bytes(ilist_table) + bytes(payload)


def pack_mt_index(names) -> bytes:
    out = bytearray()
    for nm in names:
        raw = nm.encode('ascii')
        out.append(len(raw))
        out.extend(raw)
    return bytes(out)


class MetaltechPhyreSplitTest(unittest.TestCase):
    def test_mt_index_parser_valid_and_invalid(self):
        self.assertEqual(
            ss.metaltech_mt_index(pack_mt_index(['chunk_0.mt', 'chunk_1.mt'])),
            ['chunk_0.mt', 'chunk_1.mt'],
        )
        self.assertIsNone(ss.metaltech_mt_index(b''))
        self.assertIsNone(ss.metaltech_mt_index(b'\x00'))
        self.assertIsNone(ss.metaltech_mt_index(b'\x10short.mt'))
        self.assertIsNone(ss.metaltech_mt_index(pack_mt_index(['sub/chunk.mt'])))
        self.assertIsNone(ss.metaltech_mt_index(pack_mt_index(['bad\\chunk.mt'])))
        self.assertIsNone(ss.metaltech_mt_index(pack_mt_index(['not_mt.bin'])))
        self.assertIsNone(ss.metaltech_mt_index(b'\x04\xff\xfe.m'))

    def test_mt_index_chunked_and_standalone_archives_extract_and_pair(self):
        vs, ps, cs = fixture.VS, fixture.PS, make_headerless_cs()
        # Add trailing control-blob padding to confirm ctl_raw[:cn] trimming.
        vs_blob = (vs[0] + b'\xaa' * 0x40, vs[1])
        ps_blob = (ps[0] + b'\xbb' * 0x20, ps[1])
        cluster1 = build_ryhp_cluster([
            ('PShaderVertexProgram', 0x27, [vs_blob]),
            ('PShaderFragmentProgram', 0x22, [ps_blob]),
        ])
        cluster2 = build_ryhp_cluster([
            ('PShaderComputeProgram', 0x2e, [cs]),
        ])
        comp_stream = raw_deflate(cluster1 + cluster2)
        mid = len(comp_stream) // 2

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sdir = root / 'bigfly'
            sdir.mkdir()
            c0 = sdir / 'scene_0.mt'
            c1 = sdir / 'scene_1.mt'
            idx = sdir / 'scene.mt.index'
            c0.write_bytes(comp_stream[:mid])
            c1.write_bytes(comp_stream[mid:])
            idx.write_bytes(pack_mt_index(['scene_0.mt', 'scene_1.mt']))

            # Standalone raw-deflate .mt, uncompressed RYHP .mt, and empty guard .mt
            solo_raw = sdir / 'IMGUI.mt'
            solo_raw.write_bytes(cluster1)
            solo_z = sdir / 'Root.mt'
            solo_z.write_bytes(raw_deflate(cluster2))
            guard = sdir / 'LoadingScreenGuard.mt'
            guard.write_bytes(b'')

            files = [
                (str(idx), 'bigfly/scene.mt.index'),
                (str(c0), 'bigfly/scene_0.mt'),
                (str(c1), 'bigfly/scene_1.mt'),
                (str(solo_raw), 'bigfly/IMGUI.mt'),
                (str(solo_z), 'bigfly/Root.mt'),
                (str(guard), 'bigfly/LoadingScreenGuard.mt'),
            ]
            jobs, claimed = ss.metaltech_mt_jobs(files)
            self.assertEqual(claimed, {p for p, _ in files})
            self.assertEqual(len(jobs), 3)

            all_keys = {}
            for job in jobs:
                _, keys, _, extra = ss.scan_file(job)
                self.assertEqual(extra, {})
                for k, v in keys.items():
                    all_keys.setdefault(k, v)

        want = {ss.skey(*vs), ss.skey(*ps), ss.skey(*cs)}
        self.assertEqual(set(all_keys), want)
        for src, _, _, _ in all_keys.values():
            self.assertIn('#PHYRE@', src)
        self.assertIn('#PHYRE@', ss.SINGLE_STAGE)

    def test_scan_blob_handles_uncompressed_ryhp_cluster(self):
        vs, ps = fixture.VS, fixture.PS
        cluster = build_ryhp_cluster([
            ('PShaderVertexProgram', 0x27, [vs]),
            ('PShaderFragmentProgram', 0x22, [ps]),
        ])
        out = []
        ss.scan_blob(cluster, '/metaltech/IMGUI.mt', out)
        got = {(st, ss.skey(ctl, code)) for _, st, ctl, code in out}
        self.assertEqual(got, {('vs', ss.skey(*vs)), ('ps', ss.skey(*ps))})

    def test_missing_chunk_corrupt_deflate_and_bad_span_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            idx = root / 'broken.mt.index'
            idx.write_bytes(pack_mt_index(['missing_0.mt']))
            with self.assertRaises(SystemExit):
                ss.metaltech_mt_jobs([(str(idx), 'broken.mt.index')])

            bad_z = root / 'bad.mt'
            bad_z.write_bytes(b'\xff\xff\xff\xffnot-deflate')
            with self.assertRaises(SystemExit):
                ss.metaltech_mt_shaders((str(bad_z),), '/bad.mt')

        vs = fixture.VS
        cluster = bytearray(build_ryhp_cluster([('PShaderVertexProgram', 0x27, [vs])]))
        # Corrupt the object's code_sz (+5) so it exceeds the instance array.
        hdr_sz, ns_sz = struct.unpack_from('<II', cluster, 4)
        obj_off = hdr_sz + ns_sz + 36
        struct.pack_into('<I', cluster, obj_off + 5, 0x01000000)
        with self.assertRaises(SystemExit):
            ss.phyre_cluster_shaders(bytes(cluster), '/corrupt.mt')


if __name__ == '__main__':
    unittest.main()
