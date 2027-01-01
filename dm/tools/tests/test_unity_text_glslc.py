"""The Unity TextAsset path of the shader split: unityfs.text_assets and shader_split.unity_text_glslc read whole GLSLC outputs a game keeps in a
TextAsset (class 49) of a serialized file (FINAL FANTASY CRYSTAL CHRONICLES Remastered Edition, Unity 2018.4: shader.switch.vfxsb). The bytes are only
decoded when the file holds the GLSLC magic, and glslc_shaders keeps only outputs that pass its checks, so a synthetic serialized file pins down that a
file without the magic is byte-identical for other games, and that only the TextAsset whose bytes hold the magic adds shaders. No game files needed."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dm.tools.tests.test_cpk_offsets import cpk, cpk_file

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '01007BB017812000'   # shader_split loads a profile at import; other tests expect no default game
import shader_split as ss
import unityfs
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had

GLSLC_MAGIC = bytes.fromhex('91688619')


def glslc_output():
    """A synthetic whole-GLSLC output that glslc_shaders accepts: the magic, the whole length at +0x44, one control section (its own length at +0x20,
    the code length at +0x704) and the code area right after it, a vertex shader (SPH word 0x400, shader type 1 in bits 10..13 → 'vs'), so glslc_stage
    and check both pass."""
    nctl, ncode = 0x850, 0x40            # control section length, code area length
    c = 0x100                            # the control section's offset: the only CTL_MAGIC in the output
    d = bytearray(c + nctl + ncode)
    d[:4] = GLSLC_MAGIC
    struct.pack_into('<I', d, 0x44, len(d))
    d[c:c + 4] = ss.CTL_MAGIC
    struct.pack_into('<I', d, c + 0x20, nctl)
    struct.pack_into('<I', d, c + 0x704, ncode)
    k = c + nctl                         # the code area starts right after the control section
    d[k:k + 4] = ss.GFX_MAGIC
    struct.pack_into('<I', d, k + 0x30, 0x400)
    return bytes(d)


def serialized_file(assets):
    """A synthetic serialized file (format 17, no type tree) whose objects are TextAssets. assets: [(name, script bytes)].
    The layout unityfs._tables reads: a 16-byte big-endian header + endianness byte, then little-endian metadata (version string, platform, no type tree,
    one type entry for class 49, the object table) and the object data; an asset given as bytes is an object of those raw bytes. Each TextAsset object = int32 name length + name + align to 4 + int32 script
    length + script, the two leading fields text_assets reads without a type tree."""
    blks = []
    for a in assets:
        if isinstance(a, bytes): blks.append(a); continue   # an object's raw bytes
        name, script = a
        nb = name.encode()
        b = struct.pack('<i', len(nb)) + nb
        b += b'\0' * (-len(b) % 4)
        b += struct.pack('<i', len(script)) + script
        blks.append(b)
    meta = bytearray()
    meta += b'2021.3.0\0'                # version string (read and discarded)
    meta += struct.pack('<i', 0)         # platform
    meta += b'\0'                        # no type tree
    meta += struct.pack('<i', 1)         # one type entry
    meta += struct.pack('<i', unityfs.CLASS_TEXT_ASSET)
    meta += b'\0'                        # unknown byte
    meta += struct.pack('<h', 0)         # unknown int16
    meta += bytes(16)                    # type hash
    meta += struct.pack('<i', len(assets))
    start = 0
    for i, blk in enumerate(blks):
        meta += b'\0' * (-len(meta) % 4)     # r.align() before each object table entry
        meta += struct.pack('<q', i + 1)     # path ID
        meta += struct.pack('<I', start)     # start, relative to the data offset
        meta += struct.pack('<I', len(blk))  # size
        meta += struct.pack('<i', 0)         # type index
        start += len(blk)
    doff = 20 + len(meta)
    fsz = doff + sum(len(b) for b in blks)
    head = struct.pack('>IIII', len(meta), fsz, 17, doff)
    return head + b'\0\0\0\0' + bytes(meta) + b''.join(blks)


def unity_bundle(asset, *, info_at_end=False):
    info = bytes(16) + struct.pack('>iIIHiqqI', 1, len(asset), len(asset), 0, 1, 0, len(asset), 0) + b'resources.assets\0'
    head = b'UnityFS\0' + struct.pack('>I', 6) + b'5.x.x\0' + b'2021.2.17f1\0'
    head += struct.pack('>qIII', len(head) + 20 + len(info) + len(asset), len(info), len(info), 0x80 if info_at_end else 0)
    return head + (asset + info if info_at_end else info + asset)


class TextAssets(unittest.TestCase):
    def test_name_and_bytes(self):
        d = serialized_file([('vfxsb', glslc_output()), ('notes', b'hello world')])
        got = list(unityfs.text_assets(d, {}))
        self.assertEqual([(pid, name) for pid, name, _ in got], [(1, 'vfxsb'), (2, 'notes')])
        self.assertEqual(got[0][2], glslc_output())
        self.assertEqual(got[1][2], b'hello world')

    def test_objects_too_short_for_the_layout(self):
        # a name whose padding runs past the object, and an object shorter than the two length fields: left out, not read past their end
        d = serialized_file([struct.pack('<i', 1) + b'ab\0\0\0', b'\0\0', ('vfxsb', glslc_output())])
        got = list(unityfs.text_assets(d, {}))
        self.assertEqual([name for _, name, _ in got], ['vfxsb'])


class UnityTextGlslc(unittest.TestCase):
    def test_reads_only_the_textasset_that_holds_the_magic(self):
        d = serialized_file([('vfxsb', glslc_output()), ('notes', b'hello world')])
        out = ss.unity_text_glslc(d, 'resources.assets')
        self.assertEqual(len(out), 1)
        where, st, ctl, code = out[0]
        self.assertEqual(where, 'resources.assets#vfxsb#GLSLC@0x0')
        self.assertEqual(st, 'vs')
        self.assertEqual(ctl[:4], ss.CTL_MAGIC)
        self.assertEqual(code[:4], ss.GFX_MAGIC)

    def test_file_without_the_magic_is_unchanged(self):
        # the magic gate: a serialized file whose TextAssets hold no GLSLC magic yields nothing, as it did before the change
        d = serialized_file([('notes', b'hello world')])
        self.assertEqual(ss.unity_text_glslc(d, 'resources.assets'), [])

    def test_reads_unity_bundle_inside_cpk(self):
        bundle = unity_bundle(serialized_file([('vfxsb', glslc_output())]))
        with tempfile.TemporaryDirectory() as temp, patch.object(ss._eng, 'COMMON', {}), patch.object(ss._eng, 'TREES', {}):
            path = str(Path(temp) / 'data.cpk')
            Path(path).write_bytes(cpk_file({'shaders.bundle': bundle}, toc_at_end=False))
            rel, shaders, pairs, trees = ss.scan_file((path, 'data.cpk', tuple(cpk.files(path))))
        self.assertEqual(rel, 'data.cpk')
        self.assertEqual([row[:2] for row in shaders.values()], [
            ('/data.cpk/d/shaders.bundle:resources.assets#vfxsb#GLSLC@0x0', 'vs'),
        ])
        self.assertEqual(pairs, set())
        self.assertEqual(trees, {})

    def test_scans_prefixed_bundle_with_end_padding(self):
        bundle = unity_bundle(serialized_file([('vfxsb', glslc_output())]), info_at_end=True)
        with tempfile.TemporaryDirectory() as temp, patch.object(ss._eng, 'COMMON', {}), patch.object(ss._eng, 'TREES', {}):
            path = Path(temp) / 'a052'
            path.write_bytes(b'X' * 153 + bundle + b'\0\0')
            _, shaders, _, _ = ss.scan_file((str(path), path.name))
        self.assertEqual([row[:2] for row in shaders.values()], [
            ('/a052:resources.assets#vfxsb#GLSLC@0x0', 'vs'),
        ])

    def test_scans_xor4_obfuscated_bundle(self):
        bundle = unity_bundle(serialized_file([('vfxsb', glslc_output())]), info_at_end=True)
        for key in (b'\x01\x00\x00\x00', b'\x12\x34\x56\x78'):
            obf = bytes(b ^ key[i & 3] for i, b in enumerate(bundle))
            with self.subTest(key=key.hex()), tempfile.TemporaryDirectory() as temp, patch.object(ss._eng, 'COMMON', {}), patch.object(ss._eng, 'TREES', {}):
                path = Path(temp) / 'model_base.bytes'
                path.write_bytes(obf)
                _, shaders, _, _ = ss.scan_file((str(path), path.name))
            self.assertEqual([row[:2] for row in shaders.values()], [
                ('/model_base.bytes:resources.assets#vfxsb#GLSLC@0x0', 'vs'),
            ])

    def test_ignores_incidental_or_incomplete_bundle_headers(self):
        bundle = unity_bundle(serialized_file([]))
        xor_trunc = bytes(b ^ (1 if (i & 3) == 0 else 0) for i, b in enumerate(bundle[:-1]))
        xor_extra = bytes(b ^ (1 if (i & 3) == 0 else 0) for i, b in enumerate(bundle + b'\0'))
        for data in (b'X' * 256 + bundle, b'prefix' + bundle[:-1], b'prefix' + bundle + b'other data', b'prefix' + bundle + b'\x01', xor_trunc, xor_extra):
            with self.subTest(bytes=len(data)):
                self.assertIsNone(unityfs.bundle_payload(data))


if __name__ == '__main__':
    unittest.main()
