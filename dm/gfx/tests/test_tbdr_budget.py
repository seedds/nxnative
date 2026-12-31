"""Budget table export regression: small logs with closed-form expectations, no game or GPU needed; temp files go only under run/gfx."""
import csv
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
DM_ROOT = os.environ.get('DM_ROOT') or os.path.expanduser('~/dm-work')   # Workspace root (game files, build outputs and run artifacts are all under it)

TOOL = Path(os.environ.get('TBDR_BUDGET_TOOL', Path(__file__).resolve().parents[1] / 'tools/tbdr_budget.py'))

class BudgetExport(unittest.TestCase):
    def export(self, text, shader_map=None):
        root = Path(DM_ROOT) / 'run/gfx'
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='budget_test_', dir=root) as tmp:
            log, out = Path(tmp) / 'pass.log', Path(tmp) / 'pass.tsv'
            log.write_text(text)
            profiles = Path(tmp) / 'profiles'
            profile = profiles / '0100000000000000'
            profile.mkdir(parents=True)
            (profile / 'game.tsv').write_text('name\tBudget fixture\n')
            if shader_map is not None:
                (profile / 'shader_map.tsv').write_text(shader_map)
            env = dict(os.environ, DM_GAME=profile.name, DM_GAMES_DIR=str(profiles), DM_GAMES_FIRST='1', DM_ROOT=tmp)
            p = subprocess.run([sys.executable, str(TOOL), str(log), '700', '170', '--tsv=' + str(out)], capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue(out.exists(), 'the full pass TSV was not exported')
            with out.open() as f:
                return list(csv.DictReader(f, delimiter='\t'))

    def test_all_passes_not_only_console_top25(self):
        # 30 independent 4×4 RGBA8 clears: each stores 4×4×4=64 bytes.
        rows = self.export(''.join(f'[pass] F700 P {p} c0 ser={p} fmt=70 4x4 ms1 lv0 sl0 clear\n' for p in range(1, 31)))
        self.assertEqual(len(rows), 30)
        self.assertEqual([int(x['pass']) for x in rows], list(range(1, 31)))
        self.assertEqual(sum(int(x['store_bytes']) for x in rows), 1920)
        self.assertTrue(all(x['draw_source'] == 'clear_only' for x in rows))

    def test_draws_attachment_bytes_and_untruncated_shader_keys(self):
        key = '0123456789abcdef'
        log = f'''[pass] F700 P 501 c0 ser=1 fmt=70 4x4 ms1 lv0 sl0 load
[pass] F700 Z 501 c ser=1 lv0 sl0 dontcare why=0
[pass] F700 P 502 c0 ser=2 fmt=70 8x4 ms1 lv0 sl0 clear
[pass] F700 K 502 st1 key={key}_b nb=1
[pass] F700 B 502 st1 tex reg0 tid=1 real ser=12 fmt=70 8x4x1
[pass] F700 R 502 st1 ser=12
[pass] F700 d 502 fs={key}_b vc=3
[pass] F700 d 502 fs={key}_b vc=3
'''
        for shader_map, name in ((None, key[:8]), (f'fixture.bin\t0\tpixel\t{key}\tfixture\n', 'fixture')):
            with self.subTest(shader_map=shader_map):
                rows = self.export(log, shader_map)
                self.assertEqual((rows[0]['load_bytes'], rows[0]['store_bytes']), ('64', '0'))
                self.assertEqual((rows[1]['draws'], rows[1]['draw_source']), ('2', 'PASSDUMP_ALL'))
                self.assertEqual(rows[1]['fragment_keys'], key)
                self.assertEqual(rows[1]['fragment_names'], name)
                self.assertEqual(rows[1]['texture_est_bytes'], '128')
                self.assertEqual(rows[1]['unknown_textures'], '0')

    def test_unknown_texture_metadata_is_reported(self):
        rows = self.export('''[pass] F700 P 1 c0 ser=1 fmt=70 4x4 ms1 lv0 sl0 clear
[pass] F700 R 1 st1 ser=99
[pass] F700 d 1 fs=unknown_b vc=3
''')
        self.assertEqual(rows[0]['unknown_textures'], '1')
        self.assertEqual(rows[0]['texture_est_bytes'], '64')

    def test_texture_views_do_not_leak_between_passes(self):
        # Both passes output 8×4; the actual bound views of the same ser=99 are 8×4 and 4×4 respectively.
        # RGBA8: independent expectations of 128 / 64 bytes; the later pass's size must not overwrite the earlier pass's.
        rows = self.export('''[pass] F700 P 1 c0 ser=1 fmt=70 8x4 ms1 lv0 sl0 clear
[pass] F700 B 1 st1 tex reg0 tid=1 real ser=99 fmt=70 8x4x1
[pass] F700 R 1 st1 ser=99
[pass] F700 d 1 fs=unknown_b vc=3
[pass] F700 P 2 c0 ser=2 fmt=70 8x4 ms1 lv0 sl0 clear
[pass] F700 B 2 st1 tex reg0 tid=2 real ser=99 fmt=70 4x4x1
[pass] F700 R 2 st1 ser=99
[pass] F700 d 2 fs=unknown_b vc=3
''')
        self.assertEqual([x['texture_est_bytes'] for x in rows], ['128', '64'])

    def test_distinct_views_within_same_pass_are_kept(self):
        rows = self.export('''[pass] F700 P 1 c0 ser=1 fmt=70 8x4 ms1 lv0 sl0 clear
[pass] F700 B 1 st1 tex reg0 tid=1 real ser=99 fmt=70 8x4x1
[pass] F700 R 1 st1 ser=99
[pass] F700 B 1 st1 tex reg1 tid=2 real ser=99 fmt=70 4x4x1
[pass] F700 R 1 st1 ser=99
[pass] F700 d 1 fs=unknown_b vc=3
''')
        self.assertEqual(rows[0]['texture_est_bytes'], '192')

    def test_rg16f_rg32f_and_stencil_only_format_sizes(self):
        # 4×4: fmt=105 (RG32Float) = 8 B/px -> 128 B; fmt=65 (RG16Float) sampled = 4 B/px -> 64 B;
        # fmt=260 stencil-only (s) = 1 B/px -> 16 B.
        rows = self.export('''[pass] F700 P 1 c0 ser=1 fmt=105 4x4 ms1 lv0 sl0 clear mtl=0x1000
[pass] F700 P 1 s ser=2 fmt=260 4x4 load (stencil only)
[pass] F700 B 1 st1 tex reg0 tid=1 real ser=10 fmt=65 4x4x1
[pass] F700 R 1 st1 ser=10
[pass] F700 d 1 fs=unknown_b vc=3
''')
        self.assertEqual(rows[0]['load_bytes'], '16')
        self.assertEqual(rows[0]['store_bytes'], '144')
        self.assertEqual(rows[0]['texture_est_bytes'], '64')

    def test_observed_passes_per_pass_draw_counts_and_non_graphics_reads(self):
        key = 'fedcba9876543210'
        rows = self.export(f'''[pass] F700 M 0 set_rt n=1 depth=0 empty=0 enc=0
[pass] F700 O 1 set_viewports first=0 n=1
[pass] F700 P 1 c0 ser=1 fmt=70 4x4 ms1 lv0 sl0 clear
[pass] F700 K 1 st1 key={key}_b nb=1
[pass] F700 D 1 prim=4 vc=3 inst=1 blend=0 wm=f dt=0 dw=0 df=8 st=0 sc=0,0,4,4 tgt=4x4 vp=0,0,4,4
[pass] F700 B 1 st5 tex reg0 tid=7 real ser=99 fmt=70 4x4x1
[pass] F700 R 1 st5 ser=99
[pass] F700 P 2 d ser=2 fmt=260 4x4 clear
[pass] F700 D 2 prim=4 vc=0 inst=1 blend=0 wm=f dt=1 dw=1 df=2 st=0 sc=0,0,4,4 tgt=4x4 vp=0,0,4,4
[pass] F700 N 3 pass skipped (no attachment could be attached) mode=0
[pass] F700 Z 3 draw skipped (before the pass begins): empty direct draw (count=0)
[pass] F700 K 4 st1 key={key}_b nb=1
[pass] F700 d 4 fs={key}_b vc=3
''')
        self.assertEqual([int(r['pass']) for r in rows], [1, 2, 4])
        self.assertEqual((rows[0]['draws'], rows[0]['draw_source']), ('1', 'shader_bindings'))
        self.assertEqual((rows[0]['sampled_serials'], rows[0]['texture_est_bytes']), ('', '0'))
        self.assertEqual((rows[1]['draws'], rows[1]['draw_source']), ('1', 'first_draw'))
        self.assertEqual((rows[2]['draws'], rows[2]['draw_source']), ('1', 'PASSDUMP_ALL'))


class TbdrAnalysisTools(unittest.TestCase):
    def _run_tool(self, name, text):
        tool = Path(__file__).resolve().parents[1] / 'tools' / name
        root = Path(DM_ROOT) / 'run/gfx'
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='tbdr_tool_', dir=root) as tmp:
            log = Path(tmp) / 'pass.log'
            log.write_text(text)
            p = subprocess.run([sys.executable, str(tool), str(log)], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout

    def test_load_dead_identifies_fullscreen_candidate_and_skips_blend(self):
        log = '''[pass] F10 P 1 c0 ser=10 fmt=70 1000x1000 lv0 sl0 load
[pass] F10 D 1 prim=4 vc=3 inst=1 blend=0 wm=f dt=0 dw=0 df=8 st=0 sc=0,0,1000,1000 tgt=1000x1000 vp=0,0,1000,1000
[pass] F10 P 2 c0 ser=11 fmt=70 1000x1000 lv0 sl0 load
[pass] F10 D 2 prim=4 vc=3 inst=1 blend=1 wm=f dt=0 dw=0 df=8 st=0 sc=0,0,1000,1000 tgt=1000x1000 vp=0,0,1000,1000
'''
        out = self._run_tool('tbdr_load_dead.py', log)
        self.assertIn('attachment loads 8.0 MB; candidates (fullscreen first draw, no dependency) 4.0 MB (50%)', out)
        self.assertIn('candidate pass 1 c0 ser=10 fmt70 4.0 MB', out)

    def test_pass_merge_detects_mergeable_and_self_sampled_splits(self):
        log = '''[pass] F20 P 1 c0 ser=5 fmt=70 1000x1000 lv0 sl0 clear
[pass] F20 P 2 c0 ser=5 fmt=70 1000x1000 lv0 sl0 load
[pass] F20 P 3 c0 ser=5 fmt=70 1000x1000 lv0 sl0 load
[pass] F20 R 3 st1 ser=5
'''
        out = self._run_tool('tbdr_pass_merge.py', log)
        self.assertIn('3 passes', out)
        self.assertIn('1; merging saves 8.0 MB/frame', out)
        self.assertIn('1→2: c0:ser5  4.0 MB', out)

    def test_store_dead_tracks_overwrites_and_reads(self):
        log = '''[pass] F30 P 1 c0 ser=1 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F30 P 1 d ser=2 fmt=260 1000x1000 lv0 sl0 clear
[pass] F30 P 2 c0 ser=1 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F30 R 2 st1 ser=2
[pass] F31 P 3 c0 ser=1 fmt=70 1000x1000 ms1 lv0 sl0 load mtl=0x1000
'''
        out = self._run_tool('tbdr_store_dead.py', log)
        self.assertIn('frame 30: attachment stores 3, 13.0 MB; provably unneeded 1, 4.0 MB (31%)', out)

    def test_store_dead_keeps_presented_snapshot_source(self):
        log = '''[pass] F30 P 1 c0 ser=3 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F30 X ser=3 snapshot=2305843009213693953
[pass] F31 P 2 c0 ser=3 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
'''
        out = self._run_tool('tbdr_store_dead.py', log)
        self.assertIn('frame 30: attachment stores 1, 4.0 MB; provably unneeded 0, 0.0 MB (0%)', out)

    def test_prefixed_mtl_rows_stencil_only_and_empty_logs(self):
        log = '''12:00:00 [pass] F40 P 1 c0 ser=10 fmt=70 1000x1000 ms1 lv0 sl0 load mtl=0xdeadbeef
12:00:00 [pass] F40 P 1 s ser=11 fmt=260 1000x1000 load (stencil only)
12:00:00 [pass] F40 D 1 prim=4 vc=3 inst=1 blend=0 wm=f dt=0 dw=0 df=8 st=0 sc=0,0,1000,1000 tgt=1000x1000 vp=0,0,1000,1000
'''
        out = self._run_tool('tbdr_load_dead.py', log)
        self.assertIn('attachment loads 5.0 MB; candidates (fullscreen first draw, no dependency) 4.0 MB (80%)', out)
        self.assertIn('candidate pass 1 c0 ser=10 fmt70 4.0 MB', out)
        for tool in ('tbdr_load_dead.py', 'tbdr_pass_merge.py', 'tbdr_store_dead.py'):
            with self.subTest(tool=tool):
                self.assertIn('no [pass]', self._run_tool(tool, ''))

    def test_pass_merge_blocks_intervening_reads_buffer_backed_and_gaps(self):
        log = '''[pass] F20 P 1 c0 ser=5 fmt=70 1000x1000 lv0 sl0 clear
[pass] F20 T src=5 dst=buffer
[pass] F20 P 2 c0 ser=5 fmt=70 1000x1000 lv0 sl0 load
[pass] F20 R 2 st5 ser=5
[pass] F20 P 3 c0 ser=5 fmt=70 1000x1000 lv0 sl0 load
[pass] F20 W 3 st6 reg0 tid=2 real ser=5 fmt=70 1000x1000 view_sl=0 array=1 target=2 shader wants target 2
[pass] F20 P 4 c0 ser=5 fmt=70 1000x1000 lv0 sl0 load
[pass] F20 A 4 alias: c0 1000x1000 fmt 70 load 2 store 1: buffer-backed heap=0x0
[pass] F20 P 5 c0 ser=5 fmt=70 1000x1000 lv0 sl0 load
[pass] F20 P 6 attachment-less 1000x1000
[pass] F20 P 7 c0 ser=5 fmt=70 1000x1000 lv0 sl0 load
[pass] F20 P 8 c0 ser=5 fmt=70 1000x1000 lv0 sl0 load
'''
        out = self._run_tool('tbdr_pass_merge.py', log)
        self.assertIn('7 passes with attachments', out)
        self.assertIn(': 1; merging saves 8.0 MB/frame', out)
        self.assertIn('7→8: c0:ser5  4.0 MB', out)

    def test_store_dead_keeps_copy_cpu_image_and_buffer_backed_stores(self):
        log = '''[pass] F29 X ser=99
[pass] F30 P 1 c0 ser=1 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F30 P 1 c1 ser=2 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F30 P 1 c2 ser=3 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F30 P 1 c3 ser=4 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F30 P 1 c4 ser=5 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F30 P 1 c5 ser=6 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F30 A 1 alias: c4 1000x1000 fmt 70 load 0 store 1: buffer-backed heap=0x0
[pass] F30 T src=1 dst=buffer
[pass] F30 T mip_batch ser=2 lv0..2 sl0 (2 steps)
[pass] F30 U cpu_read ser=3 lv0 sl0 xyz=0,0,0 size=1000,1000,1 dst=0x1000 row=4000 img=4000000
[pass] F30 W 1 st5 reg0 tid=1 real ser=4 fmt=70 1000x1000 view_sl=0 array=1 target=2 shader wants target 2
[pass] F31 P 2 c0 ser=1 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F31 P 2 c1 ser=2 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F31 P 2 c2 ser=3 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F31 P 2 c3 ser=4 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F31 P 2 c4 ser=5 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
[pass] F31 P 2 c5 ser=6 fmt=70 1000x1000 ms1 lv0 sl0 clear mtl=0x1000
'''
        out = self._run_tool('tbdr_store_dead.py', log)
        self.assertIn('frame 30: attachment stores 6, 24.0 MB; provably unneeded 1, 4.0 MB (17%) for the reads in this dump only', out)


if __name__ == '__main__':
    unittest.main()
