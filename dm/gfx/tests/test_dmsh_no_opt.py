#!/usr/bin/env python3
"""The profile's shader_no_opt: the shaders it names are compiled without the front end's optimizer (dmsh_rewrite.no_opt, a pragma after the includes), for pixel shaders Apple's
GPU compiler for the M3 and later cannot encode after -O1 (`LLVM ERROR: Failed to encode.`; STREET FIGHTER 6's 13bdfe72a271949b, df2c9e8e1f79287d, 9b7d5e02a9edbc16). The key
counts only in the cache keys of the shaders it names (dmsh_chain.shared_rows), so listing a shader builds that shader again and no other. With DMSH_TEST_METAL=1 a shader with
the pragma goes through the chain's Metal compile and must keep an optimized standard library call out of the code it marks."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import dmsh_chain
import dmsh_rewrite

SRC = '#pragma clang diagnostic ignored "-Wmissing-prototypes"\n\n#include <metal_stdlib>\n#include <simd/simd.h>\n\nusing namespace metal;\n\n' \
      'struct main0_out { float4 c [[color(0)]]; };\nfragment main0_out main0(float4 p [[position]])\n{\n    main0_out out = {};\n    out.c = p * 2.0;\n    return out;\n}\n'


class Profile:
    def __init__(self, rows): self.rows = rows


class NoOptTests(unittest.TestCase):
    def test_pragma_after_the_includes(self):
        out = dmsh_rewrite.no_opt(SRC)
        head, tail = out.split(dmsh_rewrite.NO_OPT)
        self.assertTrue(head.endswith('using namespace metal;\n'))
        self.assertIn('#include <metal_stdlib>', head)
        self.assertIn('fragment main0_out main0', tail)
        self.assertEqual(out.replace(dmsh_rewrite.NO_OPT, ''), SRC)

    def test_once(self):
        once = dmsh_rewrite.no_opt(SRC)
        self.assertEqual(dmsh_rewrite.no_opt(once), once)

    def test_a_source_without_the_namespace_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'using namespace metal'):
            dmsh_rewrite.no_opt('fragment float4 f() { return 0; }\n')

    def test_the_key_leaves_other_shaders_keys_alone(self):
        rows = [('shader_groups', ['re_chunk=sdf']), ('nvn_x', ['1'])]
        listed = rows + [('shader_no_opt', ['13bdfe72a271949b', 'df2c9e8e1f79287d'])]
        self.assertEqual(dmsh_chain.shared_rows(Profile(listed)), dmsh_chain.shared_rows(Profile(rows)))
        self.assertIn(b'shader_no_opt', dmsh_chain.profile_rows(Profile(listed)))   # the library's input digest still sees it

    @unittest.skipUnless(os.environ.get('DMSH_TEST_METAL') == '1', 'DMSH_TEST_METAL=1 compiles with the chain flags')
    def test_metal_keeps_the_marked_code_unoptimized(self):
        with tempfile.TemporaryDirectory() as d:
            def ir(src):
                p = Path(d) / 'x.metal'; p.write_text(src)
                subprocess.run([*dmsh_chain.mac_metal()[:4], '-S', '-emit-llvm', *dmsh_chain.mac_metal()[5:], str(p), '-o', str(Path(d) / 'x.ll')], check=True)
                return (Path(d) / 'x.ll').read_text()
            self.assertNotIn('optnone', ir(SRC))
            self.assertIn('optnone', ir(dmsh_rewrite.no_opt(SRC)))


if __name__ == '__main__':
    unittest.main()
