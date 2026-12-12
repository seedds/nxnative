"""Tears of the Kingdom – Nintendo Switch 2 Edition: the grass-distance stubs, without game files.

Checks:
- grass_distance(ctx): for the 1.4.3 build (STUBS key), each of the 25 pinned loads is asserted at its site, branched to a stub of the load, the two kept registers, the state
  page's ADRP, the four words of grass_apply and a B back to site + 4; GRASS_DISTANCE is declared; with no state page nothing is installed.
- every stub run on ARM64, its ADRP replaced by a mov from x17 and its B back by a ret: with k = 0 (the field unset) a finite loaded factor comes back bit for bit, with -1/3 and -0.5
  it is f + f*k exactly (fmaf); x16, all 128 bits of v31 and the flags (NZCV) are what they were before.
"""
import importlib.util
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nso_asm import ADRP, B   # noqa: E402
spec = importlib.util.spec_from_file_location('totk_sw2_patches', Path(__file__).resolve().parents[2] / 'games/0400F2C0115B6001/patches.py')
assert spec is not None and spec.loader is not None
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


def ctx_for(state):
    pos, words, sites, puts = [0x40f5000], [], [], []
    def emit(w):
        words.append(w)
        pos[0] += 4
    return types.SimpleNamespace(here=lambda: pos[0], emit=emit, site=lambda off, orig: sites.append((off, orig)), put=lambda off, ws, why: puts.append((off, ws)),
                                 state=state, capabilities=set()), words, sites, puts


class TotkSw2GrassEmitter(unittest.TestCase):
    def test_build_and_sites(self):
        self.assertEqual(list(patch.STUBS), ['6fc84352f8ff29908d3e708f11be183a'])
        self.assertEqual(len(patch.grass_sites), 25)
        self.assertEqual(len({s for s, _ in patch.grass_sites}), 25)
        for site, load in patch.grass_sites:   # ldr s<t>,[x<n>,#0x4c]: no s31, no x16 / x17 base
            self.assertEqual(load & 0xfffffc00, 0xbd404c00, hex(site))
            self.assertNotEqual(load & 0x1f, 31, hex(site))
            self.assertNotIn((load >> 5) & 0x1f, (16, 17), hex(site))

    def test_stubs_and_sites(self):
        state = 0x3c34000
        ctx, words, sites, puts = ctx_for(state)
        patch.grass_distance(ctx)
        self.assertEqual(ctx.capabilities, {'GRASS_DISTANCE'})
        self.assertEqual(sites, [(s, struct.pack('<I', w).hex()) for s, w in patch.grass_sites])
        start = 0x40f5000
        for i, (site, load) in enumerate(patch.grass_sites):
            stub = start + i * 9 * 4
            self.assertEqual(puts[i], (site, [B(site, stub)]))
            self.assertEqual(words[i * 9:(i + 1) * 9], [load, *patch.grass_keep, ADRP(16, stub + 12, state), *patch.grass_apply(load), B(stub + 32, site + 4)])

    def test_no_state_page_no_stubs(self):
        ctx, words, sites, puts = ctx_for(0)
        patch.grass_distance(ctx)
        self.assertEqual((words, sites, puts, ctx.capabilities), ([], [], [], set()))


@unittest.skipUnless(platform.system() == 'Darwin' and platform.machine() == 'arm64' and shutil.which('clang'), 'needs macOS arm64 and clang')
class TotkSw2GrassRun(unittest.TestCase):
    def test_every_stub(self):
        asm, decl, calls = ['.text'], [], []
        for i, (site, load) in enumerate(patch.grass_sites):
            t, n = load & 0x1f, (load >> 5) & 0x1f
            body = [load, *patch.grass_keep, 0xaa1103f0, *patch.grass_apply(load), 0xd65f03c0]   # mov x16,x17 for the ADRP; ret for the B back
            asm += [f'// site main+0x{site:x}: ldr s{t},[x{n},#0x4c]', '.p2align 2', f'_stub_{i}:', *[f'    .long 0x{w:08x}' for w in body],
                    # void run_i(void *view, void *state, uint64_t nzcv, uint64_t out[6]): out = the result's bits, x16, -, NZCV after, v31's two halves
                    '.p2align 2', f'.globl _run_{i}', f'_run_{i}:',
                    '    stp x29, x30, [sp, #-48]!', '    stp x19, x20, [sp, #16]', '    stp d8, d9, [sp, #32]',
                    '    mov x19, x3', f'    mov x{n}, x0', '    mov x17, x1', '    mov x16, #0x1616', '    mov x20, #0x2727', '    fmov d31, x16', '    mov v31.d[1], x20', '    msr nzcv, x2',
                    f'    bl _stub_{i}', '    mrs x20, nzcv',
                    f'    str s{t}, [x19]', '    str x16, [x19, #8]', '    str q31, [x19, #32]', '    str x20, [x19, #24]',
                    '    ldp d8, d9, [sp, #32]', '    ldp x19, x20, [sp, #16]', '    ldp x29, x30, [sp], #48', '    ret']
            decl.append(f'void run_{i}(void *view, void *state, uint64_t nzcv, uint64_t out[6]);')
            calls.append(f'run_{i}')
        c_src = '#include <assert.h>\n#include <math.h>\n#include <stdint.h>\n#include <stdio.h>\n#include <string.h>\n' + '\n'.join(decl) + f'''
typedef void (*run_fn)(void *, void *, uint64_t, uint64_t *);
static const run_fn runs[] = {{{', '.join(calls)}}};
int main(void) {{
    const float ks[] = {{0.0f, 1.0f / 1.5f - 1.0f, -0.5f}}, fs[] = {{0.2454f, 0.8f, 1.0f, 3.75f}};
    const uint64_t flags[] = {{0, 0xf0000000ull, 0x60000000ull, 0x20000000ull}};
    for (unsigned i = 0; i < sizeof runs / sizeof *runs; i++)
        for (unsigned a = 0; a < 3; a++)
            for (unsigned b = 0; b < 4; b++)
                for (unsigned c = 0; c < 4; c++) {{
                    float view[32] = {{0}}; uint8_t state[0x100] = {{0}}; uint64_t out[6] = {{0}};
                    memcpy((uint8_t *)view + 0x4c, &fs[b], 4); memcpy(state + 0x44, &ks[a], 4);
                    runs[i](view, state, flags[c], out);
                    float got; uint32_t bits = (uint32_t)out[0]; memcpy(&got, &bits, 4);
                    float want = a ? fmaf(fs[b], ks[a], fs[b]) : fs[b];
                    assert(memcmp(&got, &want, 4) == 0);
                    assert(out[1] == 0x1616 && out[3] == flags[c] && out[4] == 0x1616 && out[5] == 0x2727);
                }}
    puts("ok");
    return 0;
}}
'''
        with tempfile.TemporaryDirectory(prefix='dm-totk-sw2-grass-') as tmp:
            work = Path(tmp)
            (work / 'stub.s').write_text('\n'.join(asm) + '\n')
            (work / 'test.c').write_text(c_src)
            comp = subprocess.run(['clang', '-arch', 'arm64', '-O1', '-Wall', '-Wextra', '-Werror', str(work / 'test.c'), str(work / 'stub.s'), '-o', str(work / 'test')],
                                  capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            run = subprocess.run([str(work / 'test')], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(run.stdout.strip(), 'ok')


if __name__ == '__main__':
    unittest.main()
