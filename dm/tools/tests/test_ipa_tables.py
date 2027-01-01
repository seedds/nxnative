"""The iOS packager's production table-copy step, with synthetic files and no game or SDK."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]


class IpaTables(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profile, self.patched, self.tables = [self.root / n for n in ('profile', 'patched', 'tables')]
        for p in (self.profile, self.patched, self.tables): p.mkdir()
        for name in ('shader_map.tsv', 'c1_full.tsv'):
            (self.profile / name).write_text(name + '\n')
        for suffix in ('fixups', 'gates', 'cuts', 'obs'):
            (self.patched / f'main.{suffix}.tsv').write_text(suffix + '\n')

    def stage(self, api, setup=''):
        script = (REPO / 'dm/ios/tools/build_ipa.sh').read_text()
        start = script.index('program_tables() {')
        end = script.index('\n}', start) + 2
        env = {k: v for k, v in os.environ.items() if k != 'DM_PYTHON'}
        env.update(GD=str(self.profile), PATCHED=str(self.patched), TD=str(self.tables),
                   GFXAPI=api, DM=str(REPO / 'dm'), GAME='test', VNACP='absent')
        # Settings generation is outside this test. All table copies use the real cp.
        helpers = 'set -u\ndie() { echo "FAIL: $*"; exit 1; }\nt() { echo "$*"; }\npython3() { :; }\n'
        return subprocess.run(['bash', '-c', helpers + setup + script[start:end] + '\nprogram_tables\n'],
                              env=env, capture_output=True, text=True)

    def test_no_recorded_seed_is_optional_for_every_api(self):
        for api in ('nvn', 'vulkan', 'gl'):
            with self.subTest(api=api):
                result = self.stage(api)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual((self.tables / 'shader_map.tsv').read_bytes(), b'shader_map.tsv\n')
                self.assertFalse((self.tables / 'pso_manifest.tsv').exists())
                self.assertIn('pso_manifest.tsv', result.stdout)

    def test_recorded_seed_is_preserved_for_every_api(self):
        seed = b'# recorded list\nS\t1234567890abcdef\tvertex\nC\tabcdef1234567890\n'
        (self.profile / 'pso_manifest.tsv').write_bytes(seed)
        for api in ('nvn', 'vulkan', 'gl'):
            with self.subTest(api=api):
                result = self.stage(api)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual((self.tables / 'pso_manifest.tsv').read_bytes(), seed)

    def test_gzipped_seed_is_preferred_over_plain_for_every_api(self):
        import gzip
        (self.profile / 'pso_manifest.tsv').write_bytes(b'C\tplain\n')
        gz = gzip.compress(b'C\tgzipped\n', compresslevel=6, mtime=0)
        (self.profile / 'pso_manifest.tsv.gz').write_bytes(gz)
        for api in ('nvn', 'vulkan', 'gl'):
            with self.subTest(api=api):
                (self.tables / 'pso_manifest.tsv').unlink(missing_ok=True)
                (self.tables / 'pso_manifest.tsv.gz').unlink(missing_ok=True)
                result = self.stage(api)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual((self.tables / 'pso_manifest.tsv.gz').read_bytes(), gz)
                self.assertFalse((self.tables / 'pso_manifest.tsv').exists())

    def test_missing_required_shader_map_fails_for_nvn_only(self):
        (self.profile / 'shader_map.tsv').unlink()
        self.assertNotEqual(self.stage('nvn').returncode, 0)
        for api in ('vulkan', 'gl'):
            with self.subTest(api=api):
                result = self.stage(api)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse((self.tables / 'shader_map.tsv').exists())

    def test_missing_required_nvn_constants_still_fails(self):
        (self.profile / 'c1_full.tsv').unlink()
        self.assertNotEqual(self.stage('nvn').returncode, 0)

    def test_shaderless_program_does_not_stage_shader_tables(self):
        result = self.stage('none')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.tables / 'main.fixups.tsv').is_file())
        self.assertFalse((self.tables / 'shader_map.tsv').exists())
        self.assertFalse((self.tables / 'c1_full.tsv').exists())

    def test_seed_copy_failure_still_fails(self):
        (self.profile / 'pso_manifest.tsv').write_text('C\t1234567890abcdef\n')
        # A present seed must not silently disappear when the destination refuses writes.
        result = self.stage('nvn', 'cp() { for arg in "$@"; do case "$arg" in */pso_manifest.tsv) return 1;; esac; done; command cp "$@"; }\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL:', result.stdout)

    def test_c1_header_check_accepts_clean_and_legacy_headers_only(self):
        script = (REPO / 'dm/ios/tools/build_ipa.sh').read_text()
        line = next(ln.strip().removesuffix('; fi') for ln in script.splitlines() if 'c1_full.tsv' in ln and 'grep' in ln)
        env = dict(os.environ, GD=str(self.profile), V='0123456789ab', IN='aaaaaaaaaaaa')
        def check(header):
            (self.profile / 'c1_full.tsv').write_text(header)
            return subprocess.run(['bash', '-c', f'die() {{ exit 1; }}\n{line}\n'], env=env, capture_output=True, text=True).returncode
        self.assertEqual(check('# chain b-0123456789ab inputs aaaaaaaaaaaa\n'), 0)
        self.assertEqual(check('# chain b-0123456789ab inputs aaaaaaaaaaaa 2026-11-01T21:36:26+00:00\n'), 0)
        self.assertNotEqual(check('# chain b-0123456789ab inputs aaaaaaaaaaaa0\n'), 0)
        self.assertNotEqual(check('# chain b-0123456789ab inputs bbbbbbbbbbbb\n'), 0)

    def test_arm32_tables_stage_without_gates_including_bracketed_paths(self):
        patched = self.root / 'Game [0100EA80032EA000]' / 'patched'
        patched.mkdir(parents=True)
        for mod in ('main', 'sdk'):
            (patched / f'{mod}.fixups.tsv').write_text('# ARCH\t32\n# TEXT_END\t4000\n')
        self.patched = patched
        result = self.stage('nvn')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for mod in ('main', 'sdk'):
            self.assertEqual((self.tables / f'{mod}.fixups.tsv').read_text(), '# ARCH\t32\n# TEXT_END\t4000\n')
        self.assertFalse((self.tables / 'main.gates.tsv').exists())
        # Optional extra tables are still copied when present on an ARM32 folder.
        (patched / 'main.cuts.tsv').write_text('cuts\n')
        result = self.stage('nvn')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.tables / 'main.cuts.tsv').read_text(), 'cuts\n')

    def test_64bit_tables_still_require_gates(self):
        (self.patched / 'main.gates.tsv').unlink()
        result = self.stage('nvn')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('copy rewriter tables', result.stdout)

    def test_check_program_validates_arm32_and_arm64_module_sets(self):
        script = (REPO / 'dm/ios/tools/build_ipa.sh').read_text()
        start = script.index('check_program() {')
        end = script.index('\n}', start) + 2
        helpers = (
            'set -u\n'
            'die() { echo "FAIL: $*"; exit 1; }\n'
            't() { :; }\n'
            'python3() {\n'
            '  if [ "${2:-}" = modules ]; then echo "main sdk"; return 0; fi\n'
            '  return 0\n'
            '}\n'
        )
        def run_check(patched):
            env = {k: v for k, v in os.environ.items() if k != 'DM_PYTHON'}
            env.update(PATCHED=str(patched), ROMFS='unused', MARKER='unused',
                       GFXAPI='none', DM=str(REPO / 'dm'), GAME='test', GD=str(self.profile))
            return subprocess.run(['bash', '-c', helpers + script[start:end] + '\ncheck_program\n'],
                                  env=env, capture_output=True, text=True)

        arm32 = self.root / 'arm32 [0100EA80032EA000]'
        arm32.mkdir()
        for mod in ('main', 'sdk'):
            (arm32 / f'{mod}.fixups.tsv').write_text('# ARCH\t32\n')
            for ext in ('bin', 'tr.bin', 'tr.idx'):
                (arm32 / f'{mod}.{ext}').write_bytes(b'x')
        res = run_check(arm32)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

        for ext in ('bin', 'tr.bin', 'tr.idx', 'fixups.tsv'):
            with self.subTest(missing=f'sdk.{ext}'):
                p = arm32 / f'sdk.{ext}'
                saved = p.read_bytes()
                p.unlink()
                try:
                    self.assertNotEqual(run_check(arm32).returncode, 0)
                finally:
                    p.write_bytes(saved)

        # ARCH 32 fixups must not pass on a stale 64-bit .patched.bin alone.
        for ext in ('bin', 'tr.bin', 'tr.idx'): (arm32 / f'sdk.{ext}').unlink()
        (arm32 / 'sdk.patched.bin').write_bytes(b'x')
        self.assertNotEqual(run_check(arm32).returncode, 0)

        # 64-bit fixups must require .patched.bin and reject ARM32 files alone.
        arm64 = self.root / 'arm64'
        arm64.mkdir()
        for mod in ('main', 'sdk'):
            (arm64 / f'{mod}.fixups.tsv').write_text('# TEXT_END\t4000\n')
            (arm64 / f'{mod}.patched.bin').write_bytes(b'x')
        res = run_check(arm64)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        (arm64 / 'sdk.patched.bin').unlink()
        for ext in ('bin', 'tr.bin', 'tr.idx'): (arm64 / f'sdk.{ext}').write_bytes(b'x')
        self.assertNotEqual(run_check(arm64).returncode, 0)


if __name__ == '__main__': unittest.main()
