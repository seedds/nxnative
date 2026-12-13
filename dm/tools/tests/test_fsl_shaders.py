#!/usr/bin/env python3
"""Standalone regression tests for nxnative @FSL SPIR-V extraction.

Run: python -m unittest discover -s dm/tools/tests -p test_fsl_shaders.py
No game assets or third-party packages required.
"""
import ast
import hashlib
import struct
import tempfile
import unittest
from pathlib import Path
from typing import cast


def load_functions(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    wanted = {"whole_module", "fsl_module", "shader_inputs", "embedded_modules", "spirv_inputs", "spirv_sources"}
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
    namespace = {"struct": struct, "hashlib": hashlib, "os": __import__("os"),
                 "SPIRV_MAGIC": bytes.fromhex("03022307"), "MATERIAL_MAGIC": b"unused",
                 "vk_gro": type("Gro", (), {"is_shader_archive": staticmethod(lambda *args: False)})()}
    exec(
    compile(
        ast.Module(body=cast(list[ast.stmt], nodes), type_ignores=[]),
        str(path),
        "exec",
    ),
    namespace,
)
    return namespace


def spirv():
    # Minimal structurally valid SPIR-V: 5-word header + OpNop.
    return struct.pack("<6I", 0x07230203, 0x00010000, 0, 8, 0, 0x00010000)


def fsl(module=None, offset=60, size=None):
    module = spirv() if module is None else module
    header = bytearray(max(60, offset))
    header[:4] = b"@FSL"
    struct.pack_into("<I", header, 44, offset)
    struct.pack_into("<I", header, 52, len(module) if size is None else size)
    return bytes(header) + module


class FSLTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = load_functions(Path(__file__).resolve().parents[2] / "gfx" / "tools" / "vk_shaders.py")

    def test_valid_module(self):
        self.assertEqual(self.ns["fsl_module"](fsl()), (60, spirv()))

    def test_invalid_magic(self):
        self.assertIsNone(self.ns["fsl_module"](b"XXXX" + fsl()[4:]))

    def test_short_header(self):
        self.assertIsNone(self.ns["fsl_module"](b"@FSL"))

    def test_invalid_offset(self):
        self.assertIsNone(self.ns["fsl_module"](fsl(offset=60, size=24)[:44] + struct.pack("<I", 20) + fsl()[48:]))

    def test_truncated_module(self):
        self.assertIsNone(self.ns["fsl_module"](fsl()[:-4]))

    def test_unaligned_length(self):
        self.assertIsNone(self.ns["fsl_module"](fsl(size=23)))

    def test_bad_spirv_instruction(self):
        self.assertIsNone(self.ns["fsl_module"](fsl(spirv()[:-4] + b"\0\0\0\0")))

    def test_discovery_and_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "one.frag").write_bytes(fsl())
            (root / "two.vert").write_bytes(fsl())
            (root / "bad.frag").write_bytes(b"@FSL" + b"\0" * 80)
            (root / "plain.spv").write_bytes(spirv())
            kinds = [kind for _, kind in self.ns["spirv_inputs"](str(root))]
            self.assertEqual(kinds.count("fsl"), 2)
            self.assertEqual(kinds.count("spirv"), 1)
            found = list(self.ns["spirv_sources"]([str(root)]))
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0][0], hashlib.sha256(spirv()).hexdigest()[:16])


if __name__ == "__main__":
    unittest.main(verbosity=2)
