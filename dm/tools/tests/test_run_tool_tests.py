"""Tests for dm/tools/run_tool_tests.py (parallel unittest file runner used by Tool tests CI)."""
import io
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import run_tool_tests   # noqa: E402


class RunToolTests(unittest.TestCase):
    def test_parallel_run_passes_writes_logs_and_runs_concurrently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Two test files that each create a ready marker and wait for the sibling's marker:
            # proves both execute concurrently under jobs=2 (would time out if run serially).
            for name, peer in (('test_a.py', 'b.ready'), ('test_b.py', 'a.ready')):
                mine = f'{name[5]}.ready'
                (root / name).write_text(
                    'import pathlib, time, unittest\n'
                    'class T(unittest.TestCase):\n'
                    '    def test_sync(self):\n'
                    f'        d = pathlib.Path({str(root)!r})\n'
                    f'        (d / {mine!r}).write_text("ok")\n'
                    '        end = time.monotonic() + 5.0\n'
                    f'        while not (d / {peer!r}).exists() and time.monotonic() < end:\n'
                    '            time.sleep(0.01)\n'
                    f'        self.assertTrue((d / {peer!r}).exists(), "did not run concurrently")\n'
                )
            logs = root / 'logs'
            buf = io.StringIO()
            rc = run_tool_tests.run_all([str(root / 'test_a.py'), str(root / 'test_b.py')], jobs=2, logs=logs, gha=True, stream=buf)
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertTrue((logs / 'test_a.py.log').is_file())
            self.assertTrue((logs / 'test_b.py.log').is_file())
            out = buf.getvalue()
            self.assertIn('::group::', out)
            self.assertIn('::endgroup::', out)
            self.assertNotIn('::error::', out)
            self.assertIn('Ran 2 test files', out)
            self.assertIn('0 failed', out)

    def test_failure_runs_all_files_and_emits_error_annotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok = root / 'test_ok.py'
            bad = root / 'test_bad.py'
            ok.write_text('import unittest\nclass T(unittest.TestCase):\n    def test_ok(self): self.assertEqual(1, 1)\n')
            bad.write_text('import unittest\nclass T(unittest.TestCase):\n    def test_bad(self): self.assertEqual(1, 2)\n')
            logs = root / 'logs'
            buf = io.StringIO()
            rc = run_tool_tests.run_all([str(ok), str(bad)], jobs=2, logs=logs, gha=True, stream=buf)
            self.assertEqual(rc, 1)
            out = buf.getvalue()
            self.assertIn(f'::error::{bad} failed', out)
            self.assertIn('1 failed', out)
            self.assertIn('OK', (logs / 'test_ok.py.log').read_text())
            self.assertIn('FAILED', (logs / 'test_bad.py.log').read_text())

    def test_duplicate_basenames_get_distinct_log_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = root / 'dir1/test_dup.py'
            b = root / 'dir2/test_dup.py'
            a.parent.mkdir(); b.parent.mkdir()
            a.write_text('import unittest\nclass T(unittest.TestCase):\n    def test_one(self): pass\n')
            b.write_text('import unittest\nclass T(unittest.TestCase):\n    def test_two(self): pass\n')
            logs = root / 'logs'
            buf = io.StringIO()
            rc = run_tool_tests.run_all([str(a), str(b)], jobs=2, logs=logs, stream=buf)
            self.assertEqual(rc, 0, buf.getvalue())
            log_files = sorted(logs.glob('*.log'))
            self.assertEqual(len(log_files), 2)

    def test_order_files_dispatches_largest_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            small = root / 'test_a_small.py'; small.write_text('x' * 10)
            big = root / 'test_z_big.py'; big.write_text('x' * 1000)
            self.assertEqual(run_tool_tests.order_files([str(small), str(big)]), [str(big), str(small)])

    def test_disables_msbuild_node_reuse_and_server_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / 'test_env.py'
            t.write_text(
                'import os, unittest\n'
                'class T(unittest.TestCase):\n'
                '    def test_env(self):\n'
                '        self.assertEqual(os.environ.get("MSBUILDDISABLENODEREUSE"), "1")\n'
                '        self.assertEqual(os.environ.get("DOTNET_CLI_DO_NOT_USE_MSBUILD_SERVER"), "1")\n'
            )
            buf = io.StringIO()
            rc = run_tool_tests.run_all([str(t)], jobs=1, stream=buf)
            self.assertEqual(rc, 0, buf.getvalue())

    def test_continue_on_error_returns_zero_and_emits_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / 'test_bad.py'
            bad.write_text('import unittest\nclass T(unittest.TestCase):\n    def test_bad(self): self.assertEqual(1, 2)\n')
            buf = io.StringIO()
            rc = run_tool_tests.run_all([str(bad)], jobs=1, gha=True, stream=buf, continue_on_error=True)
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn(f'::warning::{bad} failed', out)
            self.assertNotIn('::error::', out)

    def test_platform_buckets_partition_all_default_files(self):
        all_files = run_tool_tests.default_files()
        portable = run_tool_tests.filter_bucket(all_files, 'portable')
        macos = run_tool_tests.filter_bucket(all_files, 'macos')
        self.assertEqual(set(portable) & set(macos), set())
        self.assertEqual(set(portable) | set(macos), set(all_files))
        self.assertGreater(len(portable), 50)
        self.assertGreater(len(macos), 50)
        self.assertIn('dm/tools/tests/test_docs.py', portable)
        self.assertIn('dm/tools/tests/test_nsp_work_dir.py', portable)
        for path in (
            'dm/tools/tests/test_nsp_mac_app.py',
            'dm/ios/tests/test_launcher_storage.py',
            'dm/ios/tests/test_pack_ipa.py',
            'dm/tools/tests/test_easf.py',
            'dm/tools/tests/test_make_shared_fonts.py',
            'dm/tools/tests/test_rpf6.py',
            'dm/tools/tests/test_split_datnx.py',
            'dm/tools/tests/test_tree_tar.py',
            'dm/tools/tests/test_uepak_iostore.py',
        ):
            self.assertIn(path, macos)


if __name__ == '__main__':
    unittest.main()
