"""patch_nso.py's layout and fixups.tsv header for a module with two patch areas, the back one used or empty."""
import ast
import io
from pathlib import Path
from typing import Any
import unittest

SRC = Path(__file__).resolve().parents[1] / 'patch_nso.py'
TREE = ast.parse(SRC.read_text(encoding='utf-8'))
LAYOUT_IF: list[ast.stmt] = [
    n for n in ast.walk(TREE)
    if isinstance(n, ast.If) and any(
        isinstance(s, ast.Assign) and ast.unparse(s) == 'IMAGE_SIZE = BACK_OFF + BACK_LEN' for s in n.body
    )
]
HEADER_IF: list[ast.stmt] = [
    n for n in ast.walk(TREE)
    if isinstance(n, ast.If) and len(n.body) == 1
    and isinstance(n.body[0], ast.Expr) and '# BACK_OFF\\t' in ast.unparse(n.body[0])
]


class BackPatchArea(unittest.TestCase):
    def layout(
        self, patch_front: bytearray, patch_back: bytearray, image_size: int = 0x147e4000, back_off: int = 0x147f0000
    ) -> tuple[int, bytearray]:
        self.assertEqual(len(LAYOUT_IF), 1)
        back_len = (len(patch_back) + 0x3FFF) & ~0x3FFF
        ns: dict[str, Any] = {
            'TWO': True,
            'IMAGE_SIZE': image_size,
            'BACK_OFF': back_off,
            'BACK_LEN': back_len,
            'patch': bytearray(patch_front),
            'patch_back': bytearray(patch_back),
        }
        exec(compile(ast.Module(body=LAYOUT_IF, type_ignores=[]), str(SRC), 'exec'), ns)
        return ns['IMAGE_SIZE'], ns['patch']

    def header(self, back_len: int) -> str:
        self.assertEqual(len(HEADER_IF), 1)
        f = io.StringIO()
        ns: dict[str, Any] = {'f': f, 'TWO': True, 'BACK_OFF': 0x147f0000, 'BACK_LEN': back_len}
        exec(compile(ast.Module(body=HEADER_IF, type_ignores=[]), str(SRC), 'exec'), ns)
        return f.getvalue()

    def test_used_area_is_packed_and_written(self):
        front, back = bytearray(b'\x11' * 0x123), bytearray(b'\x22' * 0x45)
        image_size, patch = self.layout(front, back)
        self.assertEqual(image_size, 0x147f0000 + 0x4000)
        self.assertEqual(len(patch), 0x8000)
        self.assertEqual(patch[:len(front)], front)
        self.assertEqual(patch[len(front):0x4000], bytearray(0x4000 - len(front)))
        self.assertEqual(patch[0x4000:0x4000 + len(back)], back)
        self.assertEqual(patch[0x4000 + len(back):], bytearray(0x4000 - len(back)))
        self.assertEqual(self.header(0x8000), '# BACK_OFF\t0x147f0000\n# BACK_LEN\t0x8000\n')

    def test_empty_area_keeps_front_only_layout_and_header(self):   # loader.c refuses a back area of length 0
        front = bytearray(b'\x11' * 0x123)
        image_size, patch = self.layout(front, bytearray(), image_size=0x147e4000)
        self.assertEqual(image_size, 0x147e4000)
        self.assertEqual(patch, front)
        self.assertEqual(self.header(0), '')


if __name__ == '__main__':
    unittest.main()
