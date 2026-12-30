"""Keep dm/host/Makefile's host_headers target and every make -n caller in step.

lint_c.py, gen_build.py, compile_check.py, and build_ipa_from_nsp.py all inspect
`make -n -B dmhost` after pre-generating headers. On a developer's machine,
leftover files in dm/host/gen/ can hide a missing header target until CI fails
on a clean checkout. Checking `make -n -B` catches any new generated header
added to dmhost without adding it to host_headers, even on a dirty tree.
"""
from __future__ import annotations

from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lint_c as lint

REPO = Path(__file__).resolve().parents[3]
GAME = '010015100B514000'
GEN_H_RE = re.compile(r'\bgen/[A-Za-z0-9_./-]+\.h\b')


def dry_run_generated_headers(target: str, *extra_args: str) -> set[str]:
    r = subprocess.run(
        ['make', '-s', '-n', '-B', '-C', str(REPO / 'dm/host'), f'GAME={GAME}', 'CCACHE=', *extra_args, target],
        capture_output=True,
        text=True,
        check=True,
    )
    out: set[str] = set()
    for line in r.stdout.splitlines():
        # Ignore compiler lines (-Igen/...); header generators name gen/.../*.h as an output argument.
        if line.lstrip().startswith(('clang', 'cc ', 'ar ', 'rm ', 'dsymutil')):
            continue
        out.update(GEN_H_RE.findall(line))
    return out


class HostHeaders(unittest.TestCase):
    def test_host_headers_covers_every_generated_header_of_dmhost(self):
        for sdk in ('macosx', 'iphoneos'):
            with self.subTest(sdk=sdk):
                dmhost_hdrs = dry_run_generated_headers('dmhost', f'MSL_SDK={sdk}')
                target_hdrs = dry_run_generated_headers('host_headers', f'MSL_SDK={sdk}')
                self.assertTrue(dmhost_hdrs, 'make -n dmhost produced no generated headers')
                self.assertEqual(
                    target_hdrs,
                    dmhost_hdrs,
                    'dm/host/Makefile: host_headers must build every gen/*.h header that dmhost builds',
                )
                self.assertNotIn(f'gen/{GAME}/game_profile.h', target_hdrs)
                self.assertIn(f'gen/msl-{sdk}/host_msl_gen.h', target_hdrs)
                self.assertIn('gen/arm32_bridges_gen.h', target_hdrs)

    def test_make_dry_run_callers_build_host_headers(self):
        callers = (
            'dm/tools/lint_c.py',
            'dm/ios/tools/gen_build.py',
            'dm/ios/tools/compile_check.py',
            'scripts/build_ipa_from_nsp.py',
        )
        for rel in callers:
            with self.subTest(caller=rel):
                text = (REPO / rel).read_text()
                self.assertIn("'host_headers'", text, f'{rel} must build host_headers before make -n dmhost')
                self.assertIn("'CCACHE='", text, f'{rel} must suppress CCACHE during make -n discovery')

    def test_dry_run_discovery_ignores_exported_ccache(self):
        # Exporting CCACHE=ccache must not hide compile commands from gen_build.py or lint_c.py.
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            gen_stock, gen_ccache = d / 'stock', d / 'ccache'
            base_env = {k: v for k, v in os.environ.items() if k != 'CCACHE'}
            base_env['GAME'] = GAME
            r_stock = subprocess.run(
                [sys.executable, str(REPO / 'dm/ios/tools/gen_build.py'), str(REPO / 'dm/host'), str(gen_stock)],
                env={**base_env, 'CCACHE': ''},
                capture_output=True,
                text=True,
                check=True,
            )
            r_ccache = subprocess.run(
                [sys.executable, str(REPO / 'dm/ios/tools/gen_build.py'), str(REPO / 'dm/host'), str(gen_ccache)],
                env={**base_env, 'CCACHE': 'ccache'},
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(r_ccache.stdout, r_stock.stdout)
            self.assertEqual(
                sorted(p.name for p in (gen_ccache / 'src').iterdir()),
                sorted(p.name for p in (gen_stock / 'src').iterdir()),
            )
            self.assertGreater(len(list((gen_ccache / 'src').iterdir())), 100)

        old_ccache = os.environ.get('CCACHE')
        try:
            os.environ['CCACHE'] = ''
            stock_entries = [e for cwd, line in lint.dry_run('dm/host', ['dmhost'], GAME) for e in lint.entries(cwd, line, '')]
            os.environ['CCACHE'] = 'ccache'
            ccache_entries = [e for cwd, line in lint.dry_run('dm/host', ['dmhost'], GAME) for e in lint.entries(cwd, line, '')]
        finally:
            if old_ccache is None:
                os.environ.pop('CCACHE', None)
            else:
                os.environ['CCACHE'] = old_ccache
        self.assertEqual(ccache_entries, stock_entries)
        self.assertGreater(len(ccache_entries), 100)

    def test_lint_c_dry_run_ignores_ambient_makeflags(self):
        # Parallel or --no-print-directory MAKEFLAGS must not corrupt recursive submake directory tracking.
        clean_keys = ('MAKEFLAGS', 'GNUMAKEFLAGS', 'MFLAGS', 'MAKELEVEL')
        saved = {k: os.environ.get(k) for k in clean_keys}
        try:
            for d in ('dm/gfx/tests', 'dm/host/tests'):
                targets = lint.make_targets(d)
                for k in clean_keys:
                    os.environ.pop(k, None)
                baseline = lint.merge_entries(e for cwd, line in lint.dry_run(d, targets, GAME) for e in lint.entries(cwd, line, ''))
                os.environ['MAKEFLAGS'] = '-j5 --no-print-directory'
                os.environ['GNUMAKEFLAGS'] = '-j5'
                os.environ['MAKELEVEL'] = '1'
                isolated = lint.merge_entries(e for cwd, line in lint.dry_run(d, targets, GAME) for e in lint.entries(cwd, line, ''))
                self.assertEqual(isolated, baseline, f'{d} dry_run differed under ambient MAKEFLAGS')
                missing = [e['file'] for e in isolated if not Path(e['file']).exists()]
                self.assertEqual(missing, [], f'{d} dry_run emitted missing source paths: {missing[:5]}')
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_build_ipa_from_nsp_fingerprints_every_generated_header(self):
        text = (REPO / 'scripts/build_ipa_from_nsp.py').read_text()
        for hdr in sorted(dry_run_generated_headers('host_headers')):
            self.assertIn(hdr, text, f'scripts/build_ipa_from_nsp.py must fingerprint {hdr}')

    def test_gen_build_isolates_stdout_for_xcconfig(self):
        # gen_build.py writes xcconfig lines to stdout; header generators must not leak into it.
        gen_build_text = (REPO / 'dm/ios/tools/gen_build.py').read_text()
        self.assertIn('stdout=sys.stderr', gen_build_text)
        with tempfile.TemporaryDirectory() as d:
            out_h = Path(d) / 'arm32_bridges_gen.h'
            r = subprocess.run(
                [sys.executable, str(REPO / 'dm/tools/gen_arm32_bridges.py'), str(out_h)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(r.stdout, '', 'gen_arm32_bridges.py must write status to stderr, not stdout')
            self.assertTrue(out_h.is_file())


if __name__ == '__main__':
    unittest.main()
