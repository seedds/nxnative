"""nso_syms.py sdk_exports: the SDK surface is read from sdk and every subsdk<N> module, never main or rtld, so a game without an sdk module is surveyed too."""
import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('nso_syms', REPO / 'dm/tools/nso_syms.py')
assert spec is not None and spec.loader is not None
ns = importlib.util.module_from_spec(spec); spec.loader.exec_module(ns)


class SdkExports(unittest.TestCase):
    def exefs(self, *names):
        d = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, d)
        for n in names: (d / n).write_bytes(b'')
        return d

    def test_modules_read(self):
        for names, want in [(('main', 'main.npdm', 'rtld', 'subsdk10', 'subsdk0', 'subsdk2', 'subsdk1'), ['subsdk0', 'subsdk1', 'subsdk2', 'subsdk10']),
                            (('main', 'rtld', 'sdk', 'subsdk9', 'subsdk_bad'), ['sdk', 'subsdk9']),
                            (('main', 'rtld'), [])]:
            seen = []
            def fake_exports(_e, m, log=seen):
                log.append(m)
                return {m + '_sym'}
            with mock.patch.object(ns, 'exports', fake_exports):
                got = ns.sdk_exports(str(self.exefs(*names)))
            self.assertEqual(seen, want); self.assertEqual(got, {m + '_sym' for m in want})


if __name__ == '__main__':
    unittest.main()
