#!/usr/bin/env python3
"""Unit tests for dm/tools/census_lib.py."""
from __future__ import annotations

import contextlib
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import census_lib
import dmsh_chain
import shader_lib


SHADER_FULL = """\
#include <metal_stdlib>
using namespace metal;

constant bool dm_at [[function_constant(0)]];
constant uint dm_opt [[function_constant(1)]];

static inline float helper_not_counted(device float* p)
{
    if (p[0] > 0.0) {
        discard_fragment();
        return 1.0;
    }
    return 0.0;
}

static inline void dm_body_main0(device float* out_buf, constant float4* fp_c0, threadgroup uint* tg, thread float& acc)
{
    bool _10 = false;
    bool _11 = false;
    spvUnsafeArray<float4, 3> _20;
    spvUnsafeArray<half2, 4> _21;
    uint _30 = _31 / _32;
    int _33 = _34 % _35;
    bool _40 = abs(fp_c0->_m0[0]) < 1.1754943508e-38;
    float _41 = _40 ? 0.0 : fp_c0->_m0[0];
    bool _42 = abs(acc) < 1.1754943508e-38;
    float _43 = _42 ? 0.0 : acc;
    bool _44 = abs(acc) < 1.1754943508e-38;
    float _45 = _44 ? 0.0 : acc;
    half _52 = as_type<half2>(as_type<uint>(_50)).x;
    half _53 = as_type<half2>(as_type<uint>(_50)).y;
    half _54 = as_type<half2>(_51).x;
    if (_43 > 0.5)
    {
        _11 = true;
        discard_fragment();
    }
    if (dm_at) { discard_fragment(); }
    do
    {
        _10 = true;
        switch (_30)
        {
            case 0u:
            {
                return;
            }
            default:
                break;
        }
    } while (false);
    out_buf[0] = _41 + _45;
}
"""

SHADER_STAGE_BODY = """\
#include <metal_stdlib>
using namespace metal;

static inline void helper_ignored()
{
    if (true) { return; }
}

static inline void dm_stage_body(constant float* vp_c1)
{
    if (vp_c1[0] > 0.0)
    {
        return;
    }
}
"""

SHADER_MAIN0 = """\
#include <metal_stdlib>
using namespace metal;

fragment void main0()
{
    return;
}
"""


def _read_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    text = path.read_text(encoding='utf-8')
    lines = text.splitlines()
    headers = [l for l in lines if l.startswith('#')]
    data_lines = [l for l in lines if not l.startswith('#')]
    rows = list(csv.DictReader(data_lines, delimiter='\t'))
    return headers, rows


class TestCensusLib(unittest.TestCase):
    def setUp(self) -> None:
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.lib = self.root / 'b-deadbeef1234'
        self.lib.mkdir()
        self.smap = self.root / 'shader_map.tsv'
        self.out = self.root / 'out.tsv'

    def _write_smap(self, entries: list[tuple[str, str, str]]) -> None:
        lines = ['package\tidx\tstage\tkey\tsource\n']
        for i, (stage, key, src) in enumerate(entries):
            lines.append(f'pkg\t{i}\t{stage}\t{key}\t{src}\n')
        self.smap.write_text(''.join(lines), encoding='utf-8')

    def _run(self, *args: str) -> str:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            census_lib.main(list(args))
        return buf.getvalue()

    def _run_fail(self, *args: str) -> tuple[int | str | None, str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            census_lib.main(list(args))
        return cm.exception.code, err.getvalue()

    def test_full_mode_metrics_and_body_detection(self) -> None:
        (self.lib / 'k_full_b.metal').write_text(SHADER_FULL, encoding='utf-8')
        (self.lib / 'k_stage_b.metal').write_text(SHADER_STAGE_BODY, encoding='utf-8')
        (self.lib / 'k_main0_b.metal').write_text(SHADER_MAIN0, encoding='utf-8')
        self._write_smap([
            ('frag', 'k_full', 'assets/mat#Standard#var0.1'),
            ('vert', 'k_stage', 'assets/mat#Standard#var0.2'),
            ('frag', 'k_main0', 'dir/water___OPT_A___OPT_B.fpo#0'),
        ])

        summary = self._run(str(self.lib), str(self.smap), str(self.out), '-j', '1')
        self.assertIn('3 shaders, 2 families', summary)
        self.assertNotIn('compile ', summary)

        headers, rows = _read_rows(self.out)
        self.assertEqual(headers, [])
        by_key = {r['key']: r for r in rows}

        # Unity family grouping (2 variants) & FromSoftware option stripping
        self.assertEqual(by_key['k_full']['family'], 'assets/mat#Standard')
        self.assertEqual(by_key['k_full']['variants'], '2')
        self.assertEqual(by_key['k_stage']['family'], 'assets/mat#Standard')
        self.assertEqual(by_key['k_stage']['variants'], '2')
        self.assertEqual(by_key['k_main0']['family'], 'water')
        self.assertEqual(by_key['k_main0']['variants'], '1')

        # k_full metrics (helper_not_counted excluded; fconst/alpha_fc full-file; dm_at discard excluded)
        r = by_key['k_full']
        self.assertEqual(r['ftz_cb'], '1')
        self.assertEqual(r['ftz_lit'], '1')
        self.assertEqual(r['ftz_var'], '1')
        self.assertEqual(r['ftz_dup'], '1')
        self.assertEqual(r['h2unpack'], '3')
        self.assertEqual(r['h2unpack_dup'], '1')
        self.assertEqual(r['loops'], '1')
        self.assertEqual(r['flags'], '2')
        self.assertEqual(r['flags_loop'], '1')
        self.assertEqual(r['tarr'], '2')
        self.assertEqual(r['tarr_b'], str(4 * 4 * 3 + 2 * 2 * 4))
        self.assertEqual(r['as_device'], '1')
        self.assertEqual(r['as_constant'], '1')
        self.assertEqual(r['as_threadgroup'], '1')
        self.assertEqual(r['as_thread'], '1')
        self.assertEqual(r['ifs'], '2')
        self.assertEqual(r['switches'], '1')
        self.assertEqual(r['returns'], '1')
        self.assertEqual(r['max_depth'], '4')
        self.assertEqual(r['discard'], '1')
        self.assertEqual(r['fconst'], '2')
        self.assertEqual(r['alpha_fc'], '1')
        self.assertEqual(r['idiv'], '2')
        self.assertEqual(r['compile_st'], '?')

        # k_stage: dm_stage_body detected, helper_ignored excluded
        rs = by_key['k_stage']
        self.assertEqual(rs['ifs'], '1')
        self.assertEqual(rs['returns'], '1')
        self.assertEqual(rs['max_depth'], '2')
        self.assertEqual(rs['as_constant'], '1')

        # k_main0: main0 fallback, flat body depth = 1
        rm = by_key['k_main0']
        self.assertEqual(rm['returns'], '1')
        self.assertEqual(rm['max_depth'], '1')

    def test_build_json_statuses_and_missing_metal(self) -> None:
        (self.lib / 'k_ok_b.metal').write_text(SHADER_MAIN0, encoding='utf-8')
        (self.lib / 'k_unlisted_b.metal').write_text(SHADER_MAIN0, encoding='utf-8')
        (self.lib / '_b_build.json').write_text(
            json.dumps([
                {'key': 'k_ok', 'st': 'ok'},
                {'key': 'k_fail', 'st': 'metal_err'},
            ]),
            encoding='utf-8',
        )
        self._write_smap([
            ('frag', 'k_ok', 'pak#UE1'),
            ('frag', 'k_fail', 'pak#UE2'),
            ('frag', 'k_unlisted', 'pak#UE3'),
        ])

        summary = self._run(str(self.lib), str(self.smap), str(self.out), '-j', '1')
        self.assertIn('3 shaders', summary)
        self.assertIn('compile 1 ok / 1 fail', summary)

        _, rows = _read_rows(self.out)
        by_key = {r['key']: r for r in rows}
        self.assertEqual(by_key['k_ok']['compile_st'], 'ok')
        self.assertEqual(by_key['k_ok']['returns'], '1')
        self.assertEqual(by_key['k_unlisted']['compile_st'], '?')
        self.assertEqual(by_key['k_fail']['compile_st'], 'metal_err')
        self.assertEqual(by_key['k_fail']['lines'], '0')
        self.assertEqual(by_key['k_fail']['max_depth'], '0')

    def test_patterns_and_only_patterns(self) -> None:
        (self.lib / 'k1_b.metal').write_text(SHADER_FULL, encoding='utf-8')
        self._write_smap([('frag', 'k1', 'pak#UE0')])

        pat_file = self.root / 'pats.tsv'
        pat_file.write_text('# comment\nret\t\\breturn\\b\nfp_c\tfp_c\\d+\n', encoding='utf-8')

        # Full mode + --patterns
        self._run(str(self.lib), str(self.smap), str(self.out), '--patterns', str(pat_file), '-j', '1')
        _, rows = _read_rows(self.out)
        self.assertEqual(rows[0]['p_ret'], '1')
        self.assertEqual(rows[0]['p_fp_c'], '3')
        self.assertIn('compile_st', rows[0])

        # --only-patterns with patterns
        out_only = self.root / 'only.tsv'
        self._run(str(self.lib), str(self.smap), str(out_only), '--patterns', str(pat_file), '--only-patterns', '-j', '1')
        lines = out_only.read_text(encoding='utf-8').splitlines()
        self.assertEqual(lines[0], 'key\tstage\tfamily\tvariants\tp_ret\tp_fp_c')
        self.assertEqual(lines[1], 'k1\tfrag\tpak\t1\t1\t3')

        # --only-patterns with no patterns file: no trailing tab
        out_empty = self.root / 'only_empty.tsv'
        self._run(str(self.lib), str(self.smap), str(out_empty), '--only-patterns', '-j', '1')
        el = out_empty.read_text(encoding='utf-8').splitlines()
        self.assertEqual(el[0], 'key\tstage\tfamily\tvariants')
        self.assertEqual(el[1], 'k1\tfrag\tpak\t1')

    def test_metadata_detection_and_meta_header(self) -> None:
        (self.lib / 'k1_b.metal').write_text(SHADER_MAIN0, encoding='utf-8')
        (self.lib / 'inputs.tsv').write_text('# stamp\ngame\t0100FALLBACK\ninputs\tabc123\n', encoding='utf-8')
        self._write_smap([('frag', 'k1', 'pak#UE0')])

        # Fallback to inputs.tsv game + chain from b-<hash> + inputs digest
        out1 = self.root / 'meta1.tsv'
        summary1 = self._run(str(self.lib), str(self.smap), str(out1), '--meta-header', '-j', '1')
        self.assertIn('game=0100FALLBACK', summary1)
        self.assertIn('chain=b-deadbeef1234', summary1)
        self.assertIn('inputs=abc123', summary1)
        h1, rows1 = _read_rows(out1)
        self.assertEqual(h1, ['# game\t0100FALLBACK', '# chain\tb-deadbeef1234', '# inputs\tabc123'])
        self.assertEqual(len(rows1), 1)

        # Sibling game.tsv overrides inputs.tsv game
        (self.root / 'game.tsv').write_text('# meta\ntitle_id\t0400TEST\nname\tSample Game\n', encoding='utf-8')
        out2 = self.root / 'meta2.tsv'
        self._run(str(self.lib), str(self.smap), str(out2), '--meta-header', '-j', '1')
        h2, _ = _read_rows(out2)
        self.assertIn('# game\t0400TEST (Sample Game)', h2)

        # Explicit CLI flags override auto-detection
        out3 = self.root / 'meta3.tsv'
        self._run(
            str(self.lib), str(self.smap), str(out3),
            '--game', 'Custom', '--engine', 'Unreal', '--api', 'NVN', '--chain', 'b-custom',
            '--meta-header', '-j', '1',
        )
        h3, _ = _read_rows(out3)
        self.assertEqual(
            h3,
            [
                '# game\tCustom',
                '# engine\tUnreal',
                '# api\tNVN',
                '# chain\tb-custom',
                '# inputs\tabc123',
            ],
        )

    def test_multiprocessing_parity_and_packed_image(self) -> None:
        files: dict[str, bytes] = {
            'inputs.tsv': b'# stamp\ngame\t0100IMG\ninputs\tfeedface\n',
            '_b_build.json': json.dumps([
                {'key': 'k0', 'st': 'ok'},
                {'key': 'k1', 'st': 'ok'},
                {'key': 'k2', 'st': 'ok'},
                {'key': 'k3', 'st': 'ok'},
                {'key': 'k4', 'st': 'err_translate'},
            ]).encode('utf-8'),
            'k0_b.metal': SHADER_FULL.encode('utf-8'),
            'k1_b.metal': SHADER_STAGE_BODY.encode('utf-8'),
            'k2_b.metal': SHADER_MAIN0.encode('utf-8'),
            'k3_b.metal': SHADER_FULL.encode('utf-8'),
        }
        for name, data in files.items():
            (self.lib / name).write_bytes(data)

        self._write_smap([
            ('frag', 'k0', 'a#S#var0.1'),
            ('vert', 'k1', 'a#S#var0.2'),
            ('frag', 'k2', 'b/f___OPT.fpo#0'),
            ('frag', 'k3', 'c#UE0'),
            ('frag', 'k4', 'c#UE1'),
        ])

        out_j1 = self.root / 'dir_j1.tsv'
        out_j2 = self.root / 'dir_j2.tsv'
        self._run(str(self.lib), str(self.smap), str(out_j1), '-j', '1')
        self._run(str(self.lib), str(self.smap), str(out_j2), '-j', '2', '--chunksize', '2')
        self.assertEqual(out_j1.read_bytes(), out_j2.read_bytes())

        # Packed shader_lib .img produces identical output (both -j 1 and -j 2)
        img = self.root / 'b-deadbeef1234.img'
        shader_lib.write(files, str(img))
        out_img_j1 = self.root / 'img_j1.tsv'
        out_img_j2 = self.root / 'img_j2.tsv'
        self._run(str(img), str(self.smap), str(out_img_j1), '-j', '1')
        self._run(str(img), str(self.smap), str(out_img_j2), '-j', '2', '--chunksize', '2')
        self.assertEqual(out_j1.read_bytes(), out_img_j1.read_bytes())
        self.assertEqual(out_j1.read_bytes(), out_img_j2.read_bytes())

    def test_chain_stamp_comparison(self) -> None:
        tree_chain = dmsh_chain.version()
        (self.lib / 'k1_b.metal').write_text(SHADER_MAIN0, encoding='utf-8')
        self._write_smap([('frag', 'k1', 'pak#UE0')])

        # Mismatched chain (b-deadbeef1234 != tree_chain) annotates summary, non-fatal
        summary_mismatch = self._run(str(self.lib), str(self.smap), str(self.out), '-j', '1')
        self.assertIn(f'chain=b-deadbeef1234 (this tree wants {tree_chain})', summary_mismatch)

        # Matching chain produces no mismatch annotation
        match_lib = self.root / f'b-{tree_chain}'
        match_lib.mkdir()
        (match_lib / 'k1_b.metal').write_text(SHADER_MAIN0, encoding='utf-8')
        summary_match = self._run(str(match_lib), str(self.smap), str(self.out), '-j', '1')
        self.assertIn(f'chain=b-{tree_chain}', summary_match)
        self.assertNotIn('this tree wants', summary_match)

    def test_error_diagnostics(self) -> None:
        (self.lib / 'k1_b.metal').write_text(SHADER_MAIN0, encoding='utf-8')
        self._write_smap([('frag', 'k1', 'pak#UE0')])

        # Bad regex in --patterns fails in parent before spawning workers
        bad_rx = self.root / 'bad_rx.tsv'
        bad_rx.write_text('broken\t[unclosed\n', encoding='utf-8')
        code, err = self._run_fail(str(self.lib), str(self.smap), str(self.out), '--patterns', str(bad_rx), '-j', '2')
        self.assertEqual(code, 1)
        self.assertIn('[RED] census_lib:', err)
        self.assertIn('invalid regex', err)

        # Malformed patterns line (missing tab)
        bad_line = self.root / 'bad_line.tsv'
        bad_line.write_text('no_tab_here\n', encoding='utf-8')
        code, err = self._run_fail(str(self.lib), str(self.smap), str(self.out), '--patterns', str(bad_line), '-j', '1')
        self.assertEqual(code, 1)
        self.assertIn('[RED] census_lib:', err)
        self.assertIn('name<TAB>regex', err)

        # Missing shader_map.tsv
        missing_smap = self.root / 'does_not_exist.tsv'
        code, err = self._run_fail(str(self.lib), str(missing_smap), str(self.out), '-j', '1')
        self.assertEqual(code, 1)
        self.assertIn('[RED] census_lib:', err)
        self.assertIn('shader_map', err)

        # Wrong directory (parent cache dir containing b-<chain>/ instead of the library itself)
        code, err = self._run_fail(str(self.root), str(self.smap), str(self.out), '-j', '1')
        self.assertEqual(code, 1)
        self.assertIn('[RED] census_lib:', err)
        self.assertIn('b-<chain>', err)

        # Nonexistent library path
        code, err = self._run_fail(str(self.root / 'b-missing'), str(self.smap), str(self.out), '-j', '1')
        self.assertEqual(code, 1)
        self.assertIn('[RED] census_lib:', err)
        self.assertIn('b-<chain>', err)


if __name__ == '__main__':
    unittest.main()
