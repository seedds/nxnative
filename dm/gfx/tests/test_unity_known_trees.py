"""The layouts unityfs.py writes out for stripped Unity files: one per supported type hash."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import unityfs

# The Shader (class 48) and ComputeShader (class 72) hashes of the Unity versions read without a bundle's tree.
# An entry dropped from KNOWN_TREES stops the split on every stripped player of that version.
SHADER_HASHES = {'5.5': '4496e93f2179252104401c8dda0a1751', '5.6': 'a70f7abc6586fb35b3a0641aa81e9375', '2017.2': '71556c0fc74d861cf024e0cd349bd987',
                 '2017.4': '266d53113fa30d2b858f2768f92eaa14', '2018.3': '8db760073e1392061e4a36995f0735af',
                 '2019.4': 'ed2a06ce7fb8203f6efb5ab5e0ce20d5', '2020.1': '31c1d774d30883c78dfe966a3fc76e7e',
                 '2020.2': '472bfa4c1a5c40f3919aaa36ff509188', '2020.3': 'a30e3dcf6c6d25153d6f64e5e41caf4e',
                 '2021.2': 'd8236c9bd87d85edb203acf352348124', '2021.3.11f1': 'e47d12aaab7beae7d1f2f7c9fa1fba32',
                 '2021.3': 'f0c184272a05e54447e36366ec4876a6', '2022.3': 'ea424a5fc1e48db62144df956f9e1005',
                 '6000.0': '2ec7223dce3af4232b14ae1441bd7999', '6000.3': '57f0dd2d4ef24437b4655529a673a936'}
COMPUTE_HASHES = {'5.5': '781bfaa64a7e305b5de35905f0292fca', '2017.4': '20291e020d10074c35d8286f5191593f', '2019.4': '1a95529ac2eb1a97cd9d2a4356bd722f',
                  '2020.1': '3560e48193e55f4b8f8a36657cb38b7f', '2020.3': 'd0171b849bb064b2424893e7d4809be5',
                  '2021.3': 'abd9135b8ce83d043fef4e9ec7f53366', '2022.3': 'bfdf63ab0ce84d5a2c765ee560d90fe7',
                  '6000.3': '43a0948a3f403068c0b31bff90ba0c9a'}


class KnownTreeTests(unittest.TestCase):
    def test_every_supported_hash_has_a_layout(self):
        for cid, hashes in ((unityfs.CLASS_SHADER, SHADER_HASHES), (unityfs.CLASS_COMPUTE_SHADER, COMPUTE_HASHES)):
            for version, h in hashes.items():
                with self.subTest(cid=cid, version=version):
                    self.assertIn((cid, bytes.fromhex(h)), unityfs.KNOWN_TREES)

    def test_unity_2021_3_shader_stage_counts_follow_layout_version(self):
        for version, has_stage_counts in (('2021.3.11f1', False), ('2021.3', True)):
            with self.subTest(version=version):
                layout = unityfs.known_tree(unityfs.CLASS_SHADER, bytes.fromhex(SHADER_HASHES[version]))
                self.assertEqual(any(field.name == 'stageCounts' for field in layout.kids), has_stage_counts)

    def test_every_layout_builds_its_root(self):
        for (cid, h), (root, _) in unityfs.KNOWN_TREES.items():
            with self.subTest(cid=cid, hash=h.hex()):
                self.assertEqual(unityfs.known_tree(cid, h).type, root)


if __name__ == '__main__':
    unittest.main()
