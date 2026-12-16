"""Embedded Mach-O section generation for ARM64 and translated ARM32 modules (dm/ios/tools/gen_embed.py)."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
GEN_EMBED = REPO / 'dm/ios/tools/gen_embed.py'
CAN_COMPILE = sys.platform == 'darwin' and bool(shutil.which('clang')) and bool(shutil.which('otool'))


class GenEmbedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_gen(self, out_dir, dst, modules, *extra):
        return subprocess.run(
            [sys.executable, str(GEN_EMBED), *extra, str(out_dir), str(dst), *modules],
            capture_output=True, text=True, check=True,
        )

    def make_arm32_dir(self, path):
        path.mkdir(parents=True, exist_ok=True)
        # main.tr.idx is 20 bytes (4 mod 8, odd ARM word count) to ensure .p2align 3 adds no trailing padding.
        files = {
            'main': (b'\x1f\x20\x03\xd5' * 3, b'MAIN_GUEST_IMG', b'IDX1' * 5),
            'sdk': (b'\x1f\x20\x03\xd5' * 5, b'SDK_IMG', b'IDX2' * 5),
        }
        for mod, (tr, img, idx) in files.items():
            (path / f'{mod}.fixups.tsv').write_text('# ARCH\t32\n# TEXT_END\t4000\n')
            (path / f'{mod}.tr.bin').write_bytes(tr)
            (path / f'{mod}.bin').write_bytes(img)
            (path / f'{mod}.tr.idx').write_bytes(idx)
        return files

    def test_arm32_assembly_and_link_flags(self):
        patched = self.root / 'patched'
        self.make_arm32_dir(patched)
        for tag in ('', 'p1'):
            with self.subTest(tag=tag):
                dst = self.root / f'embed_{tag or "single"}.S'
                extra = ('--tag', tag) if tag else ()
                flags = self.run_gen(patched, dst, ['main', 'sdk'], *extra).stdout.strip()
                asm = dst.read_text()
                self.assertEqual(flags, f'-Wl,-segprot,__DM{tag}mainW,rw,rw -Wl,-segprot,__DM{tag}sdkW,rw,rw')
                for mod in ('main', 'sdk'):
                    self.assertIn(f'.section __TEXT,__dm{tag}{mod}tr', asm)
                    self.assertIn(f'.section __DM{tag}{mod}W,__img', asm)
                    self.assertIn(f'.section __DATA,__dm{tag}{mod}ix', asm)
                    self.assertNotIn(f'__dm{tag}{mod}x0', asm)

    def test_arm64_path_unchanged(self):
        patched = self.root / 'patched64'
        patched.mkdir()
        (patched / 'main.patched.bin').write_bytes(bytes(0x10000))
        (patched / 'main.fixups.tsv').write_text(
            '# TEXT_END\t4000\n# PATCH_OFF\tc000\n# KEY_PAGE_OFF\t8000\n# KEY_PAGE_SIZE\t4000\n'
        )
        dst = self.root / 'embed64.S'
        flags = self.run_gen(patched, dst, ['main']).stdout.strip()
        asm = dst.read_text()
        self.assertEqual(flags, '-Wl,-segprot,__DMmainW,rw,rw')
        self.assertIn('.section __TEXT,__dmmainx0', asm)
        self.assertIn('.section __DMmainW,__img', asm)
        self.assertIn('.section __TEXT,__dmmainx1', asm)
        self.assertNotIn('__dmmaintr', asm)

    @unittest.skipUnless(CAN_COMPILE, 'needs macOS clang and otool')
    def test_arm32_sections_match_loader_contract_after_linking(self):
        patched = self.root / 'patched'
        files = self.make_arm32_dir(patched)
        reader = self.root / 'reader.c'
        reader.write_text(r'''
#include <mach-o/getsect.h>
#include <mach-o/ldsyms.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t *slurp(const char *path, size_t *out_sz) {
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); exit(1); }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *buf = malloc((size_t)n);
    if (n && fread(buf, 1, (size_t)n, f) != (size_t)n) exit(2);
    fclose(f);
    *out_sz = (size_t)n;
    return buf;
}

static void check_mod(const char *dir, const char *tag, const char *name) {
    char str[17], sw[17], six[17], p[512];
    snprintf(str, sizeof str, "__dm%s%str", tag, name);
    snprintf(sw,  sizeof sw,  "__DM%s%sW",  tag, name);
    snprintf(six, sizeof six, "__dm%s%six", tag, name);
    unsigned long ztr = 0, zw = 0, zix = 0;
    const uint8_t *xtr = getsectiondata(&_mh_execute_header, "__TEXT", str, &ztr);
    const uint8_t *w   = getsectiondata(&_mh_execute_header, sw, "__img", &zw);
    const uint8_t *xix = getsectiondata(&_mh_execute_header, "__DATA", six, &zix);
    if (!xtr || !w || !xix || (ztr & 0x3FFF) || ((uintptr_t)xtr & 0x3FFF)) exit(10);

    size_t tr_sz = 0, img_sz = 0, idx_sz = 0;
    snprintf(p, sizeof p, "%s/%s.tr.bin", dir, name);
    uint8_t *tr = slurp(p, &tr_sz);
    if (ztr != ((tr_sz + 0x3FFF) & ~0x3FFFull)) exit(11);
    if (memcmp(xtr, tr, tr_sz) != 0) exit(12);
    for (size_t i = tr_sz; i < ztr; i++) if (xtr[i] != 0) exit(13);

    snprintf(p, sizeof p, "%s/%s.bin", dir, name);
    uint8_t *img = slurp(p, &img_sz);
    if (zw != img_sz || memcmp(w, img, img_sz) != 0) exit(14);

    snprintf(p, sizeof p, "%s/%s.tr.idx", dir, name);
    uint8_t *idx = slurp(p, &idx_sz);
    if (zix != idx_sz || memcmp(xix, idx, idx_sz) != 0) exit(15);

    free(tr); free(img); free(idx);
}

int main(int argc, char **argv) {
    const char *dir = argv[1], *tag = argv[2];
    for (int i = 3; i < argc; i++) check_mod(dir, tag, argv[i]);
    return 0;
}
''')
        for tag in ('', 'p0'):
            with self.subTest(tag=tag):
                dst = self.root / f'link_{tag or "single"}.S'
                extra = ('--tag', tag) if tag else ()
                flags = self.run_gen(patched, dst, list(files), *extra).stdout.split()
                exe = self.root / f'reader_{tag or "single"}'
                subprocess.run(['clang', '-o', str(exe), str(reader), str(dst), *flags], check=True)
                subprocess.run([str(exe), str(patched), tag, *files], check=True)
                # Custom W segments must be rw- only (no execute permission, ITMS-90999).
                otool = subprocess.check_output(['otool', '-l', str(exe)], text=True)
                for mod in files:
                    seg = f'__DM{tag}{mod}W'
                    idx = otool.index(f'segname {seg}\n')
                    block = otool[idx:idx + 300]
                    self.assertIn('maxprot 0x00000003', block)
                    self.assertIn('initprot 0x00000003', block)


if __name__ == '__main__':
    unittest.main()
