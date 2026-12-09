"""Unity 2018.1 ComputeShader layout, without copyrighted game fixtures."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'dm/gfx/tools'))
import unityfs

HASH_2018_1 = bytes.fromhex('b2324bdca4e0f8f72db4287f5798e319')


def s(text):
    """An aligned string: length, bytes, padding to 4."""
    b = text.encode()
    return struct.pack('<i', len(b)) + b + b'\0' * (-len(b) % 4)


def resource(name, generated, bind):
    return s(name) + s(generated) + struct.pack('<i', bind)


class Compute2018LayoutTests(unittest.TestCase):
    def setUp(self):
        self.tree = unityfs.known_tree(unityfs.CLASS_COMPUTE_SHADER, HASH_2018_1)

    def test_reference_node_count(self):
        def count(n):
            return 1 + sum(count(k) for k in n.kids)
        self.assertEqual(count(self.tree), 108)

    def test_resource_has_only_bind_point(self):
        variants = next(n for n in self.tree.kids if n.name == 'variants')
        kernel = next(n for n in variants.kids[0].kids[1].kids if n.name == 'kernels').kids[0].kids[1]
        cbs = next(n for n in kernel.kids if n.name == 'cbs')
        self.assertEqual([n.name for n in cbs.kids[0].kids[1].kids], ['name', 'generatedName', 'bindPoint'])

    def test_object_reads_to_its_end(self):
        code = bytes(range(10))
        kernel = (s('KMain')
                  + struct.pack('<i', 1) + resource('Params', '<noninit>', 0)                 # cbs
                  + struct.pack('<i', 1) + resource('_Source', '_Source', 0)                   # textures
                  + struct.pack('<iIi', 1, 0xffffffff, 0)                                      # builtinSamplers
                  + struct.pack('<i', 1) + resource('_Buffer', '<noninit>', 0)                 # inBuffers
                  + struct.pack('<i', 0)                                                       # outBuffers
                  + struct.pack('<i', len(code)) + code + b'\0' * (-len(code) % 4)            # code
                  + struct.pack('<i3I', 3, 8, 8, 1))                                           # threadGroupSize
        cb = s('Params') + struct.pack('<ii', 16, 1) + s('_Scale') + struct.pack('<5i', 0, 0, 0, 1, 4)
        data = (s('Example') + struct.pack('<i', 1)
                + struct.pack('<iii', 22, 0, 1) + kernel
                + struct.pack('<i', 1) + cb
                + b'\1\0\0\0')                                                                # resourcesResolved, aligned
        reader = unityfs.Reader(data, True)
        obj = unityfs._read(reader, self.tree)
        self.assertEqual(reader.p, len(data))
        k = obj['variants'][0]['kernels'][0]
        self.assertEqual(k['name'], 'KMain')
        self.assertEqual(bytes(k['code']), code)
        self.assertEqual(list(k['threadGroupSize']), [8, 8, 1])
        self.assertEqual(k['textures'][0]['bindPoint'], 0)


if __name__ == '__main__':
    unittest.main()
