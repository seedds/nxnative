#!/usr/bin/env python3
"""Tests for dm/tools/exefs_patch.py, its patch_nso.py integration (including relayout + x18 rewriting),
and build_ipa_from_nsp.py's ExeFS patch resolution and cache-key fingerprinting."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import exefs_patch as ep   # noqa: E402

try:
    from capstone import CS_ARCH_ARM64, CS_MODE_ARM, Cs
except ImportError:
    Cs = None

BID = 'E0F3CCFAF50065AE4EA01EB5AEB13B1A45DA3348'


def w(*words: int) -> bytes:
    return b''.join(struct.pack('<I', x) for x in words)


def make_nso(text: bytes, ro: bytes, data: bytes, bid_hex: str, *, ro_off: int | None = None, data_off: int | None = None) -> bytes:
    """Build a minimal uncompressed NSO0 binary suitable for patch_nso.py."""
    text_sz = len(text)
    if ro_off is None:
        ro_off = (text_sz + 0xFFF) & ~0xFFF
    if data_off is None:
        data_off = (ro_off + len(ro) + 0xFFF) & ~0xFFF
    hdr = bytearray(0x100)
    hdr[:4] = b'NSO0'
    t_fo = 0x100
    r_fo = t_fo + text_sz
    d_fo = r_fo + len(ro)
    struct.pack_into('<III', hdr, 0x10, t_fo, 0, text_sz)
    struct.pack_into('<III', hdr, 0x20, r_fo, ro_off, len(ro))
    struct.pack_into('<III', hdr, 0x30, d_fo, data_off, len(data))
    struct.pack_into('<III', hdr, 0x60, text_sz, len(ro), len(data))
    hdr[0x40:0x40 + len(bytes.fromhex(bid_hex))] = bytes.fromhex(bid_hex)
    return bytes(hdr) + text + ro + data


def make_mod0_nso(text_words: list[int], data_bytes: bytes, bid_hex: str, *, text_size: int = 0x1000, ro_off: int = 0x1000, data_off: int = 0x2000) -> bytes:
    """Build a minimal valid NSO0 with MOD0 and an empty dynamic table in .rodata."""
    text = bytearray(text_size)
    struct.pack_into('<I', text, 4, ro_off)   # MOD0 offset at +4
    for idx, word in enumerate(text_words):
        if idx == 1:
            continue   # +4 is the MOD0 offset
        struct.pack_into('<I', text, idx * 4, word)
    ro = bytearray(0x1000)
    ro[0:4] = b'MOD0'
    struct.pack_into('<i', ro, 4, 0x20)       # dynamic at ro_off + 0x20
    struct.pack_into('<qQ', ro, 0x20, 6, ro_off + 0x60)   # DT_SYMTAB
    struct.pack_into('<qQ', ro, 0x30, 5, ro_off + 0x60)   # DT_STRTAB (0 symbols)
    data = bytearray(max(0x1000, len(data_bytes)))
    data[:len(data_bytes)] = data_bytes
    return make_nso(bytes(text), bytes(ro), bytes(data), bid_hex, ro_off=ro_off, data_off=data_off)


class Readers(unittest.TestCase):
    def test_ips_and_ips32(self):
        d = (
            b'PATCH'
            + b'\x00\x01\x10\x00\x02\xAA\xBB'
            + b'\x00\x01\x20\x00\x00\x00\x03\xCC'
            + b'\x00\x00\x10\x00\x01\xDD'
            + b'EOF'
        )
        self.assertEqual(ep.parse_ips(d), [(0x10, b'\xAA\xBB'), (0x20, b'\xCC\xCC\xCC')])
        self.assertIsNone(ep.parse_ips(b'PATCH\x00\x01'))
        self.assertIsNone(ep.parse_ips(b'NOPE!'))
        self.assertEqual(
            ep.parse_ips(b'IPS32' + b'\x00\x00\x01\x04\x00\x01\x11' + b'EEOF'),
            [(4, b'\x11')],
        )

    def test_pchtxt(self):
        t = (
            f'@nsobid-{BID}\n'
            '@flag offset_shift 0x100\n'
            '// comment\n'
            '# another comment\n'
            '00000004 DEADBEEF\n'   # before @enabled: ignored
            '@enabled_foo\n'        # unknown directive: must not enable
            '00000008 DEADBEEF\n'
            '@enabled\n'
            '00000010 AABB\n'
            '@little-endian\n'
            '00000020 11223344 // trailing\r\n'
            '00000030 "a\\n\\"b" // str\n'
            '@disabled\n'
            '00000040 FF\n'
            '@stop\n'
            '@enabled\n'
            '00000050 EE\n'
        )
        bid, recs = ep.parse_pchtxt(t)
        self.assertEqual(bid, BID)
        self.assertEqual(recs, [(0x10, b'\xAA\xBB'), (0x20, b'\x44\x33\x22\x11'), (0x30, b'a\n"b')])
        self.assertIsNone(ep.parse_pchtxt('@enabled\n0010 ABC\n')[1])
        self.assertIsNone(ep.parse_pchtxt('@enabled\n0010 "unterminated\n')[1])
        self.assertIsNone(ep.parse_pchtxt('@enabled\n0010 "ok" garbage\n')[1])
        self.assertIsNone(ep.parse_pchtxt('@flag offset_shift not_an_int\n@enabled\n')[1])
        self.assertTrue(ep.bid_match(BID[:16], BID.lower()[:32]))
        self.assertFalse(ep.bid_match(BID[:15], BID[:32]))
        self.assertFalse(ep.bid_match('not_hex_at_all_16', BID[:32]))

    def test_folder_rules_and_apply_fail_closed(self):
        with tempfile.TemporaryDirectory() as root:
            a, b, mod, badips = (os.path.join(root, n) for n in ('a', 'b', 'withmodule', 'badips'))
            for d in (a, b, mod, badips):
                os.mkdir(d)
            Path(a, 'p.pchtxt').write_text(f'@nsobid-{BID}\n@flag offset_shift 0x100\n@enabled\n00000008 01020304\n', encoding='utf-8')
            Path(b, 'q.pchtxt').write_text(f'@nsobid-{BID}\n@flag offset_shift 0x100\n@enabled\n00000008 05\n', encoding='utf-8')
            Path(b, 'other.pchtxt').write_text('@nsobid-0123456789ABCDEF\n@enabled\n0 00\n', encoding='utf-8')
            Path(mod, 'subsdk9').write_bytes(b'x')
            Path(mod, 'r.pchtxt').write_text(f'@nsobid-{BID}\n@enabled\n00000110 00\n', encoding='utf-8')
            Path(badips, 'notabuildid.ips').write_bytes(b'PATCHEOF')

            with self.assertRaisesRegex(ep.Error, 'no such ExeFS patch folder'):
                ep.files_for([os.path.join(root, 'missing')], BID[:32].lower())
            with self.assertRaisesRegex(ep.Error, 'holds a module'):
                ep.files_for([mod], BID[:32].lower())
            with self.assertRaisesRegex(ep.Error, 'hex build ID'):
                ep.files_for([badips], BID[:32].lower())

            files = ep.files_for([a, b], BID[:32].lower())
            self.assertEqual([os.path.basename(p) for p, _h, _r in files], ['p.pchtxt', 'q.pchtxt'])

            img = bytearray(32)
            with self.assertRaisesRegex(ep.Error, 'already patched differently'):
                ep.apply(img, 32, files)
            self.assertEqual(bytes(img), bytes(32))   # failed closed: image untouched

            applied, written = ep.apply(img, 32, files[:1])
            self.assertEqual([os.path.basename(p) for p, _h, _r in applied], ['p.pchtxt'])
            self.assertEqual(bytes(img[8:12]), b'\x01\x02\x03\x04')
            self.assertEqual(written, {8, 9, 10, 11})

            with self.assertRaisesRegex(ep.Error, 'past the module image'):
                ep.apply(bytearray(10), 10, files[:1])

            self.assertEqual(ep.fnv64(b''), 'cbf29ce484222325')

    def test_nested_atmosphere_patch_folders_and_display_names(self):
        with tempfile.TemporaryDirectory() as root:
            tree = Path(root, 'exefs_patches')
            mod_a = tree / '4K'
            mod_b = tree / 'Grass'
            hidden = tree / '.hidden'
            for d in (mod_a, mod_b, hidden):
                d.mkdir(parents=True)
            ips_a = mod_a / f'{BID[:16]}.ips'
            ips_a.write_bytes(b'PATCH' + b'\x00\x01\x08\x00\x02\xAA\xBB' + b'EOF')
            pch_b = mod_b / 'grass.pchtxt'
            pch_b.write_text(f'@nsobid-{BID}\n@flag offset_shift 0x100\n@enabled\n0000000C 1122\n', encoding='utf-8')
            (hidden / f'{BID[:16]}.ips').write_bytes(b'NOPE')   # hidden dirs are skipped

            files = ep.files_for([str(tree)], BID[:32].lower())
            self.assertEqual([ep.display_name(p, [str(tree)]) for p, _h, _r in files], [f'4K/{BID[:16]}.ips', 'Grass/grass.pchtxt'])
            self.assertEqual(ep.display_name(str(ips_a), [str(mod_a)]), f'{BID[:16]}.ips')

            img = bytearray(32)
            applied, written = ep.apply(img, 32, files)
            self.assertEqual(len(applied), 2)
            self.assertEqual(bytes(img[8:10]), b'\xAA\xBB')
            self.assertEqual(bytes(img[12:14]), b'\x11\x22')
            self.assertEqual(written, {8, 9, 12, 13})

            # A module binary inside a nested directory still fails closed.
            nested_mod = tree / 'bad_exefs'
            nested_mod.mkdir()
            (nested_mod / 'subsdk0').write_bytes(b'NSO0')
            with self.assertRaisesRegex(ep.Error, 'holds a module'):
                ep.files_for([str(tree)], BID[:32].lower())


@unittest.skipIf(Cs is None, 'capstone is not installed')
class CodeWords(unittest.TestCase):
    def test_hook_reaches_code_not_data(self):
        orig = bytearray(w(0xAA0103E0, 0xD503201F, 0xD65F03C0, 0) + bytes(0x30))
        img = bytearray(orig)
        patch = {0x0: w(0x14000008), 0x20: w(0x11000652, 0x17FFFFF8), 0x30: w(0x11000652, 0xDEADBEEF)}
        written: set[int] = set()
        for off, b in patch.items():
            img[off:off + len(b)] = b
            written.update(range(off, off + len(b)))
        assert Cs is not None
        code, data = ep.code_words(img, bytes(orig), written, len(img), Cs(CS_ARCH_ARM64, CS_MODE_ARM))
        self.assertEqual(sorted(code), [0x0, 0x20, 0x24])
        self.assertEqual(sorted(data), [0x30, 0x34])
        self.assertEqual(ep.data_ranges(data), [(0x30, 0x38)])

    def test_function_entry_seeds(self):
        orig = bytearray(0x40)
        img = bytearray(orig)
        # pacibsp; add w18, w18, #1; retab
        img[0x10:0x1C] = w(0xD503237F, 0x11000652, 0xD65F0BFF)
        # sub sp, sp, #0x20; stp x29, x30, [sp, #0x10]; add w18, w18, #1; ret
        img[0x20:0x30] = w(0xD10083FF, 0xA9017BFD, 0x11000652, 0xD65F03C0)
        assert Cs is not None
        written = set(range(0x10, 0x1C)) | set(range(0x20, 0x30))
        code, data = ep.code_words(img, bytes(orig), written, len(img), Cs(CS_ARCH_ARM64, CS_MODE_ARM))
        self.assertEqual(sorted(code), [0x10, 0x14, 0x18, 0x20, 0x24, 0x28, 0x2C])
        self.assertEqual(data, set())


@unittest.skipIf(Cs is None, 'capstone is not installed')
class PatchNsoIntegration(unittest.TestCase):
    def test_rewrites_mod_x18_preserves_inline_data_and_relayouts_data(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # NSO with text=0x1000, ro=0x1000..0x2000, data=0x2000..0x3000 -> mod_layout shifts data by +0x2000 to 0x4000
            # +0x00: b +0x08 (skip MOD0 at +4)
            # +0x08: nop (hook target), +0x0C: ret
            nso_bytes = make_mod0_nso([0x14000002, 0, 0xD503201F, 0xD65F03C0], b'\x11\x22\x33\x44', BID)
            src = tmp / 'main'
            src.write_bytes(nso_bytes)

            # Without DM_EXEFS_PATCHES: no main.exefs.tsv is written.
            out_clean = tmp / 'clean'
            env_clean = {k: v for k, v in os.environ.items() if k not in ('DM_EXEFS_PATCHES', 'DM_GAME')}
            subprocess.run([sys.executable, str(REPO / 'dm/tools/patch_nso.py'), str(src), str(out_clean), 'main'], env=env_clean, check=True, capture_output=True)
            self.assertFalse((out_clean / 'main.exefs.tsv').exists())

            # Patch:
            # - +0x08 (over orig mov/ret): replace +0x0C (ret, non-NOP seed) with b +0x40 (offset 0x40)
            # - +0x40: adrp x0, 0x2000 (0x90000000 | imm=2 -> 0xD0000000); add w18, w18, #1 (0x11000652); ret (0xD65F03C0)
            # - +0x60: inline data word 0x11000652 (looks like add w18, w18, #1) and 0x30444F4D (looks like adr)
            # - +0x2004 (.data): 0xAABBCCDD
            pdir = tmp / 'mod'
            pdir.mkdir()
            pch = (
                f'@nsobid-{BID}\n'
                '@flag offset_shift 0x100\n'
                '@enabled\n'
                f'0000000C {w(0x1400000D).hex()}\n'   # b 0x40 from 0x0C: (0x40-0x0C)/4 = 0xD
                f'00000040 {w(0xD0000000, 0x11000652, 0xD65F03C0).hex()}\n'
                f'00000060 {w(0x11000652, 0x30444F4D).hex()}\n'
                '00002004 AABBCCDD\n'
            )
            pch_file = pdir / 'fast.pchtxt'
            pch_file.write_text(pch, encoding='utf-8')

            out_mod = tmp / 'modded'
            env_mod = dict(env_clean, DM_EXEFS_PATCHES=str(pdir))
            subprocess.run([sys.executable, str(REPO / 'dm/tools/patch_nso.py'), str(src), str(out_mod), 'main'], env=env_mod, check=True, capture_output=True)

            # main.exefs.tsv records the baked file's FNV-64.
            tsv = (out_mod / 'main.exefs.tsv').read_text(encoding='utf-8')
            self.assertIn(f'{ep.fnv64(pch_file.read_bytes())}\tfast.pchtxt\t', tsv)

            # Nested Atmosphère patch folder records the relative display name in main.exefs.tsv.
            nested_root = tmp / 'exefs_patches'
            nested_dir = nested_root / '4K'
            nested_dir.mkdir(parents=True)
            nested_pch = nested_dir / 'fast.pchtxt'
            nested_pch.write_text(pch, encoding='utf-8')
            out_nested = tmp / 'modded_nested'
            subprocess.run([sys.executable, str(REPO / 'dm/tools/patch_nso.py'), str(src), str(out_nested), 'main'],
                           env=dict(env_clean, DM_EXEFS_PATCHES=str(nested_root)), check=True, capture_output=True)
            nested_tsv = (out_nested / 'main.exefs.tsv').read_text(encoding='utf-8')
            self.assertIn(f'{ep.fnv64(nested_pch.read_bytes())}\t4K/fast.pchtxt\t', nested_tsv)

            patched = (out_mod / 'main.patched.bin').read_bytes()
            # 1) Code cave +0x44 (add w18, w18, #1) was rewritten to a branch into the patch area (not raw 0x11000652).
            w_x18 = struct.unpack_from('<I', patched, 0x44)[0]
            self.assertNotEqual(w_x18, 0x11000652)
            self.assertEqual(w_x18 & 0xFC000000, 0x14000000)
            # 2) Inline data at +0x60..+0x68 stayed byte-for-byte untouched by both mod_layout and x18 rewriter.
            self.assertEqual(struct.unpack_from('<II', patched, 0x60), (0x11000652, 0x30444F4D))
            # 3) Mod's .data write at pre-relayout +0x2004 moved with data by +0x2000 to +0x4004.
            self.assertEqual(patched[0x4004:0x4008], b'\xAA\xBB\xCC\xDD')
            # 4) Mod's adrp at +0x40 targeting page 0x2000 was shifted by +2 pages to page 0x4000 (imm=4 -> 0x90000020).
            self.assertEqual(struct.unpack_from('<I', patched, 0x40)[0], 0x90000020)


class BuildScriptWiring(unittest.TestCase):
    def test_resolve_and_fingerprint_inputs(self):
        spec = importlib.util.spec_from_file_location('build_ipa_from_nsp_exefs_test', REPO / 'scripts/build_ipa_from_nsp.py')
        assert spec is not None and spec.loader is not None
        nsp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(nsp)
        with tempfile.TemporaryDirectory() as td:
            d1, d2 = Path(td, 'm1'), Path(td, 'm2')
            d1.mkdir(); d2.mkdir()
            p1 = d1 / 'a.pchtxt'
            p1.write_text('x', encoding='utf-8')
            self.assertEqual(nsp.resolve_exefs_patches([str(d1), str(d2)], '', ''), f'{d1.resolve()}:{d2.resolve()}')
            self.assertEqual(nsp.resolve_exefs_patches(None, '', str(d1)), str(d1.resolve()))
            with self.assertRaises(nsp.BuildError):
                nsp.resolve_exefs_patches([str(Path(td, 'missing'))], '', '')
            files1, entries1 = ep.folder_fingerprint_inputs(f'{d1}:{d2}')
            self.assertEqual(files1, [p1])
            nested = d2 / '4K'
            nested.mkdir()
            p2 = nested / f'{BID[:16]}.ips'
            p2.write_bytes(b'PATCHEOF')
            files_nested, entries_nested = ep.folder_fingerprint_inputs(f'{d1}:{d2}')
            self.assertEqual(files_nested, [p1, p2])
            self.assertNotEqual(entries1, entries_nested)
            (nested / 'subsdk0').write_bytes(b'NSO0')
            _files2, entries2 = ep.folder_fingerprint_inputs(f'{d1}:{d2}')
            self.assertNotEqual(entries_nested, entries2)

    def test_warn_unmatched_exefs_patches(self):
        spec = importlib.util.spec_from_file_location('build_ipa_from_nsp_exefs_warn_test', REPO / 'scripts/build_ipa_from_nsp.py')
        assert spec is not None and spec.loader is not None
        nsp = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(nsp)
        with tempfile.TemporaryDirectory() as td:
            patched = Path(td, 'patched')
            exefs = Path(td, 'ExeFS')
            patched.mkdir(); exefs.mkdir()
            (exefs / 'main').write_bytes(make_nso(b'\x00' * 0x10, b'', b'', BID))
            said: list[str] = []
            with mock.patch.object(nsp, 'say', said.append):
                self.assertFalse(nsp.warn_unmatched_exefs_patches('', [patched], [exefs]))
                self.assertEqual(said, [])
                self.assertTrue(nsp.warn_unmatched_exefs_patches('/tmp/patches', [patched], [exefs]))
                self.assertEqual(len(said), 1)
                self.assertIn('[RED] ExeFS code patches (/tmp/patches) matched no module', said[0])
                self.assertIn(BID[:16].upper(), said[0])
                (patched / 'main.exefs.tsv').write_text('# main\n', encoding='utf-8')
                said.clear()
                self.assertFalse(nsp.warn_unmatched_exefs_patches('/tmp/patches', [patched], [exefs]))
                self.assertEqual(said, [])


if __name__ == '__main__':
    unittest.main()
