"""Tears of the Kingdom – Nintendo Switch 2 Edition: the dynamic-resolution stub, without game files.

Checks:
- dynamic_resolution(ctx): asserts the level function's computed ret at +0x214 (the reviewed site and words are pinned), branches there to a stub of the state page's ADRP and the four words, and declares the
  DYNAMIC_RESOLUTION capability; the rule is a valid MATCH_FRAME_STEP rule.
- drs_level run on ARM64: state +0x40 = 0 (the default) answers -1 (no tier) whatever the function computed (-1, 0, 1, 2); 1 returns the computed answer. x0 is written as the
  function's int return (w0, upper half cleared), and x1..x15 and x16 are left alone.
"""
import importlib.util
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, B   # noqa: E402
import nso_match   # noqa: E402
spec = importlib.util.spec_from_file_location('totk_sw2_patches', Path(__file__).resolve().parents[2] / 'games/0400F2C0115B6001/patches.py')
assert spec is not None and spec.loader is not None
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


class TotkSw2DrsEmitter(unittest.TestCase):
    def test_rule_is_valid(self):
        rules = patch.MATCH_FRAME_STEP['main']
        self.assertEqual(len(rules), 1)
        nso_match.validate_stub(rules[0])

    def test_reviewed_site_and_words(self):
        # The computed return (+0x214); +0x21c is the other ret, after mov w0,#-1, so a stub there would never pass the game's answer through
        self.assertEqual(patch.drs_site, 0x214)
        self.assertEqual(patch.drs_level, (0xb9404211, 0x35000051, 0x12800000, 0xd65f03c0))

    def test_stub_and_site(self):
        base, area, state = 0x6b90c0, 0x40f48ec, 0x3c34000
        pos, words, sites, puts = [area], [], [], []
        def emit(w):
            words.append(w)
            pos[0] += 4
        ctx = types.SimpleNamespace(here=lambda: pos[0], emit=emit, site=lambda off, orig: sites.append((off, orig)),
                                    put=lambda off, ws, why: puts.append((off, ws)), state=state, base=base, capabilities=set(), others={})
        patch.dynamic_resolution(ctx)
        site = base + patch.drs_site
        self.assertEqual(sites, [(site, 'c0035fd6')])
        self.assertEqual(puts, [(site, [B(site, area)])])
        self.assertEqual(words, [ADRP(16, area, state), *patch.drs_level])
        self.assertEqual(ctx.capabilities, {'DYNAMIC_RESOLUTION'})


@unittest.skipUnless(platform.system() == 'Darwin' and platform.machine() == 'arm64' and shutil.which('clang'), 'needs macOS arm64 and clang')
class TotkSw2DrsRun(unittest.TestCase):
    def test_level(self):
        body = '\n'.join(f'    .long 0x{w:08x}' for w in patch.drs_level)
        asm_src = f'''.text
// uint64_t call_level(void *state, uint64_t x0, uint64_t *x1_x15): the stub reached as the level function's return, with x16 = state, x0 = the computed answer and
// x1..x15 = x1_x15[0..14]; returns x0 and writes x1..x15 and x16 back to x1_x15[0..15]
.p2align 2
.globl _call_level
_call_level:
    stp x29, x30, [sp, #-32]!
    stp x19, x20, [sp, #16]
    mov x16, x0
    mov x0, x1
    mov x19, x2
    ldp x1, x2, [x19]
    ldp x3, x4, [x19, #16]
    ldp x5, x6, [x19, #32]
    ldp x7, x8, [x19, #48]
    ldp x9, x10, [x19, #64]
    ldp x11, x12, [x19, #80]
    ldp x13, x14, [x19, #96]
    ldr x15, [x19, #112]
    bl _level_stub
    stp x1, x2, [x19]
    stp x3, x4, [x19, #16]
    stp x5, x6, [x19, #32]
    stp x7, x8, [x19, #48]
    stp x9, x10, [x19, #64]
    stp x11, x12, [x19, #80]
    stp x13, x14, [x19, #96]
    stp x15, x16, [x19, #112]
    ldp x19, x20, [sp, #16]
    ldp x29, x30, [sp], #32
    ret
_level_stub:
{body}
'''
        c_src = r'''#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
uint64_t call_level(void *state, uint64_t x0, uint64_t *x1_x15);
int main(void) {
    uint8_t state[0x100];
    const int32_t answers[] = {-1, 0, 1, 2};
    for (unsigned on = 0; on < 2; on++) {
        memset(state, 0, sizeof state);
        memcpy(state + 0x40, &on, 4);
        for (unsigned i = 0; i < 4; i++) {
            uint64_t regs[16];
            for (unsigned k = 0; k < 15; k++) regs[k] = 0x1111000000000000ull * (k + 1) + k;
            uint64_t got = call_level(state, (uint32_t)answers[i], regs);
            assert(got == (uint32_t)(on ? answers[i] : -1));
            for (unsigned k = 0; k < 15; k++) assert(regs[k] == 0x1111000000000000ull * (k + 1) + k);
            assert(regs[15] == (uint64_t)(uintptr_t)state);
        }
    }
    puts("ok");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='dm-totk-sw2-drs-') as tmp:
            work = Path(tmp)
            asm_path, c_path, exe = work / 'stub.s', work / 'test.c', work / 'test'
            asm_path.write_text(asm_src)
            c_path.write_text(c_src)
            comp = subprocess.run(['clang', '-arch', 'arm64', '-O1', '-Wall', '-Wextra', '-Werror', str(c_path), str(asm_path), '-o', str(exe)],
                                  capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(run.stdout.strip(), 'ok')


if __name__ == '__main__':
    unittest.main()
