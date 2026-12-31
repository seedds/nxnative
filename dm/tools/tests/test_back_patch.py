"""patch_nso.py's fixups.tsv header for a module with two patch areas, the back one used or empty"""
import ast
import io
from pathlib import Path
import unittest

SRC = Path(__file__).resolve().parents[1] / 'patch_nso.py'
WRITES = [n for n in ast.walk(ast.parse(SRC.read_text(encoding='utf-8'))) if isinstance(n, ast.If) and len(n.body) == 1
          and isinstance(n.body[0], ast.Expr) and '# BACK_OFF\\t' in ast.unparse(n.body[0])]


class BackPatchHeader(unittest.TestCase):
    def header(self, back_len):
        self.assertEqual(len(WRITES), 1)
        f = io.StringIO()
        exec(compile(ast.Module(body=WRITES, type_ignores=[]), str(SRC), 'exec'), {'f': f, 'TWO': True, 'BACK_OFF': 0x147f0000, 'BACK_LEN': back_len})
        return f.getvalue()

    def test_used_area_is_written(self):
        self.assertEqual(self.header(0x8000), '# BACK_OFF\t0x147f0000\n# BACK_LEN\t0x8000\n')

    def test_empty_area_is_left_out(self):   # loader.c refuses a back area of length 0
        self.assertEqual(self.header(0), '')


if __name__ == '__main__': unittest.main()
