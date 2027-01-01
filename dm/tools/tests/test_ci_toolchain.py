"""CI builds with the recommended (tested) toolchain: the Xcode that .github/workflows/tests.yml names in DEVELOPER_DIR is the recommended Xcode README tells
players to install and the NSP script names beside dmsh_chain.lock, and every macOS job runs on the GitHub image of that Xcode (xcode-<major>). The build check
compares the image's Metal compiler against the minimum and recommended lock (own_compilers.py --check-metal); this test keeps the recommended and minimum names in
step across tests.yml, README.md, own_compilers.py and scripts/build_ipa_from_nsp.py, so raising the toolchain is one change in all of them. No Xcode or network needed."""
from pathlib import Path
import re
import sys
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
import own_compilers  # noqa: E402


class Toolchain(unittest.TestCase):
    def setUp(self):
        self.workflow = (REPO / '.github/workflows/tests.yml').read_text()
        m = re.search(r'DEVELOPER_DIR: /Applications/Xcode_(\d+\.\d+)\.app/Contents/Developer', self.workflow)
        if m is None: self.fail('tests.yml: DEVELOPER_DIR names no /Applications/Xcode_<version>.app')
        self.xcode = m.group(1)
        self.min_xcode = own_compilers.MIN_XCODE_VERSION
        self.allowed_xcodes = {self.min_xcode, self.xcode}

    def test_every_macos_job_runs_on_that_xcodes_image(self):
        runners = re.findall(r'runs-on: (\S+)', self.workflow)
        self.assertTrue(runners, 'tests.yml: no runs-on')
        image = f'xcode-{self.xcode.split(".")[0]}'
        self.assertEqual(sorted({r for r in runners if r.startswith(('macos-', 'xcode-'))}), [image], f'tests.yml: every macOS job runs on {image} (Xcode {self.xcode})')

    def test_ci_checks_metal_minimum_and_recommended(self):
        self.assertIn('own_compilers.py --check-metal', self.workflow, 'tests.yml: CI must check the Metal compiler against the minimum and recommended lock')
        self.assertNotIn('own_compilers.py --check-metal --strict', self.workflow, 'tests.yml: CI uses the same minimum + recommended check as player builds')

    def test_readme_names_the_same_xcode(self):
        readme = (REPO / 'README.md').read_text()
        named = re.findall(r'\[Xcode\]\([^)]*\) (\d+\.\d+)', readme)
        self.assertEqual(set(named), {self.xcode}, f'README.md: the recommended Xcode to install is not CI\'s {self.xcode}')
        self.assertEqual(set(re.findall(r'Xcode[ -](\d+\.\d+)', readme)), self.allowed_xcodes,
                         f'README.md: Xcode versions named do not match minimum/recommended {sorted(self.allowed_xcodes)}')

    def test_metal_stop_names_the_same_xcode(self):   # own_compilers.py's stop message: the recommended and minimum Xcode (GitHub issue #717)
        text = (REPO / 'dm/gfx/tools/own_compilers.py').read_text()
        named = re.findall(r"(?m)^XCODE_VERSION = '(\d+\.\d+)'", text)
        self.assertEqual(named, [self.xcode], f'dm/gfx/tools/own_compilers.py: XCODE_VERSION is not CI\'s {self.xcode}')
        min_v = tuple(int(p) for p in self.min_xcode.split('.'))
        sdk_v = tuple(int(p) for p in own_compilers.MIN_SDK_VERSION.split('.'))
        rec_v = tuple(int(p) for p in self.xcode.split('.'))
        self.assertLessEqual(sdk_v, min_v, 'MIN_SDK_VERSION must not exceed MIN_XCODE_VERSION')
        self.assertLessEqual(min_v, rec_v, 'MIN_XCODE_VERSION must not exceed recommended XCODE_VERSION')

    def test_nsp_script_names_the_same_xcode(self):
        named = re.findall(r'Xcode (\d+\.\d+)', (REPO / 'scripts/build_ipa_from_nsp.py').read_text())
        self.assertTrue(named, 'scripts/build_ipa_from_nsp.py names no Xcode version')
        self.assertEqual(set(named), self.allowed_xcodes,
                         f'scripts/build_ipa_from_nsp.py: Xcode versions named do not match minimum/recommended {sorted(self.allowed_xcodes)}')

    def test_chain_lock_has_no_missing_tools(self):   # tool_lock.py --update-lock without MetalToolchain must not commit 'missing' into dmsh_chain.lock
        lock = dict(l.split('\t', 1) for l in (REPO / 'dm/gfx/tools/dmsh_chain.lock').read_text().splitlines() if '\t' in l and not l.startswith('#'))
        for key in ('dmsh_xlate', 'xlate_source', 'spirv-cross', 'metal_macosx', 'metal_iphoneos'):
            self.assertIn(key, lock)
            self.assertNotEqual(lock[key], 'missing', f'dm/gfx/tools/dmsh_chain.lock: {key} is missing')
            if key.startswith('metal_'):
                self.assertIn('metal version', lock[key], f'dm/gfx/tools/dmsh_chain.lock: {key} is not a Metal compiler version')
                self.assertTrue(own_compilers.meets_minimum(lock[key]), f'dm/gfx/tools/dmsh_chain.lock: {key} is below MIN_METAL_VERSION {own_compilers.MIN_METAL_VERSION}')


if __name__ == '__main__':
    unittest.main()
