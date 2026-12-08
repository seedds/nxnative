"""Tears of the Kingdom – Nintendo Switch 2 Edition: the render-scale stub and the dynamic-resolution guard it brings, without game files.

Checks:
- stub(ctx) (dynamic_resolution, then render_scale) with the view-size function matched: the guarded level stub at +0x214 and the render-scale stub at the view-size function's +0xa4 (both sites and
  all words pinned), a branch back to +0xb4, ctx.render_scale = 1 and the DYNAMIC_RESOLUTION capability.
- rs_view run on ARM64: the view's size is screen x view scale x the host render scale for 0.75 and 0.5, the game's own size for 1.0 and for 0 (a page nothing wrote), NaN and
  negative scales; s6 / s4 end as the original fmovs leave them (8.0, 16384.0 from w8); x8 and the other general registers are left alone.
- drs_level_guarded run on ARM64: Dynamic resolution off answers -1 whatever the scale; on, a scale in (0, 1) answers -1, and 0 (unset), 1.0, above 1.0, negative or NaN return the
  game's answer, and x1..x15 are left alone.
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
spec = importlib.util.spec_from_file_location('totk_sw2_patches', Path(__file__).resolve().parents[2] / 'games/0400F2C0115B6001/patches.py')
assert spec is not None and spec.loader is not None
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)


class TotkSw2RenderScaleEmitter(unittest.TestCase):
    def test_reviewed_sites_and_words(self):
        self.assertEqual((patch.rs_site, patch.rs_back), (0xa4, 0xb4))
        self.assertEqual(patch.rs_view, (0x1e240840, 0x1e250861, 0xbd401126, 0x1e2020c8, 0x5400006d, 0x1e260800, 0x1e260821, 0x1e241006, 0x1e270104))
        self.assertEqual(patch.drs_level_guarded, (0xb9404211, 0x340000f1, 0xb9401211, 0x34000091, 0x52a7f010, 0x6b10023f, 0x54000043, 0xd65f03c0, 0x12800000, 0xd65f03c0))

    def test_both_stubs(self):
        level, view, area, state = 0x6b90c0, 0x868214, 0x40f48ec, 0x3c34000
        pos, words, sites, puts = [area], [], [], []
        def emit(w):
            words.append(w)
            pos[0] += 4
        ctx = types.SimpleNamespace(here=lambda: pos[0], emit=emit, site=lambda off, orig: sites.append((off, orig)), put=lambda off, ws, why: puts.append((off, ws)),
                                    state=state, base=level, capabilities=set(), others={'render scale': view}, render_scale=0)
        patch.stub(ctx)
        rs_start = area + 4 * (1 + len(patch.drs_level_guarded))
        self.assertEqual(sites, [(level + 0x214, 'c0035fd6'), (view + 0xa4, '4008241e0610241e0401271e6108251e')])
        self.assertEqual(puts, [(level + 0x214, [B(level + 0x214, area)]), (view + 0xa4, [B(view + 0xa4, rs_start)])])
        self.assertEqual(words, [ADRP(16, area, state), *patch.drs_level_guarded,
                                 ADRP(9, rs_start, state), *patch.rs_view, B(rs_start + 4 * (1 + len(patch.rs_view)), view + 0xb4)])
        self.assertEqual(ctx.render_scale, 1)
        self.assertEqual(ctx.capabilities, {'DYNAMIC_RESOLUTION'})

    def test_without_view_function(self):
        pos, words = [0x40f48ec], []
        def emit(w):
            words.append(w)
            pos[0] += 4
        ctx = types.SimpleNamespace(here=lambda: pos[0], emit=emit, site=lambda off, orig: None, put=lambda off, ws, why: None, state=0x3c34000, base=0x6b90c0,
                                    capabilities=set(), others={'render scale': None}, render_scale=0)
        patch.stub(ctx)
        self.assertEqual(words[1:], list(patch.drs_level))
        self.assertEqual(ctx.render_scale, 0)


@unittest.skipUnless(platform.system() == 'Darwin' and platform.machine() == 'arm64' and shutil.which('clang'), 'needs macOS arm64 and clang')
class TotkSw2RenderScaleRun(unittest.TestCase):
    def test_stubs(self):
        view = '\n'.join(f'    .long 0x{w:08x}' for w in patch.rs_view)
        level = '\n'.join(f'    .long 0x{w:08x}' for w in patch.drs_level_guarded)
        asm_src = f'''.text
// void call_view(void *state, float in[4], float out[4], uint64_t gp[8]): x9 = state, s2..s5 = in[0..3], w8 = 16384.0's bits; the view stub's words, then out = s0, s1, s4, s6
// and gp[0] = x8, gp[1..7] = x0..x6 after it (x0..x6 seeded with gp[1..7])
.p2align 2
.globl _call_view
_call_view:
    stp x19, x20, [sp, #-32]!
    stp x21, x22, [sp, #16]
    mov x19, x2
    mov x20, x3
    mov x9, x0
    ldp s2, s3, [x1]
    ldp s4, s5, [x1, #8]
    mov w8, #0x46800000
    ldp x0, x1, [x20, #8]
    ldp x2, x3, [x20, #24]
    ldp x4, x5, [x20, #40]
    ldr x6, [x20, #56]
{view}
    stp s0, s1, [x19]
    stp s4, s6, [x19, #8]
    str x8, [x20]
    stp x0, x1, [x20, #8]
    stp x2, x3, [x20, #24]
    stp x4, x5, [x20, #40]
    str x6, [x20, #56]
    ldp x21, x22, [sp, #16]
    ldp x19, x20, [sp], #32
    ret

// uint64_t call_level(void *state, uint64_t x0, uint64_t gp[15]): the guarded level stub reached as the function's return, x16 = state, x1..x15 = gp[0..14] and written back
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
    str x15, [x19, #112]
    ldp x19, x20, [sp, #16]
    ldp x29, x30, [sp], #32
    ret
_level_stub:
{level}
'''
        c_src = r'''#include <assert.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
void call_view(void *state, float in[4], float out[4], uint64_t gp[8]);
uint64_t call_level(void *state, uint64_t x0, uint64_t gp[15]);
static void put_f(uint8_t *s, unsigned off, float v) { memcpy(s + off, &v, 4); }
static void put_u(uint8_t *s, unsigned off, uint32_t v) { memcpy(s + off, &v, 4); }
int main(void) {
    uint8_t state[0x100];
    // the view stub: a 2560x1440 screen (s2, s3 after the function's own multiplies) and a view scale of 1.0 / 0.9
    const float scales[] = {0.75f, 0.5f, 1.0f, 0.0f, NAN, -0.5f};
    const float want[] = {0.75f, 0.5f, 1.0f, 1.0f, 1.0f, 1.0f};
    const float vscale[] = {1.0f, 0.9f};
    for (unsigned v = 0; v < 2; v++)
        for (unsigned i = 0; i < 6; i++) {
            memset(state, 0, sizeof state);
            put_f(state, 0x10, scales[i]);
            float in[4] = {2560.0f, 1440.0f, vscale[v], vscale[v] * 0.5f}, out[4];
            uint64_t gp[8] = {0x46800000, 11, 22, 33, 44, 55, 66, 77};
            call_view(state, in, out, gp);
            assert(out[0] == 2560.0f * vscale[v] * want[i] && out[1] == 1440.0f * (vscale[v] * 0.5f) * want[i]);
            assert(out[2] == 16384.0f && out[3] == 8.0f);
            assert(gp[0] == 0x46800000 && gp[1] == 11 && gp[2] == 22 && gp[3] == 33 && gp[4] == 44 && gp[5] == 55 && gp[6] == 66 && gp[7] == 77);
        }
    // the guarded level stub
    const int32_t answers[] = {-1, 0, 1, 2};
    const uint32_t bits[] = {0, 0x3f800000u, 0x3f400000u, 0x3f000000u, 0x3fc00000u, 0xbf000000u, 0x7fc00000u};   // unset, 1.0, 0.75, 0.5, 1.5, -0.5, NaN
    const int below[] = {0, 0, 1, 1, 0, 0, 0};
    for (unsigned on = 0; on < 2; on++)
        for (unsigned b = 0; b < 7; b++)
            for (unsigned a = 0; a < 4; a++) {
                memset(state, 0, sizeof state);
                put_u(state, 0x40, on);
                put_u(state, 0x10, bits[b]);
                uint64_t gp[15];
                for (unsigned k = 0; k < 15; k++) gp[k] = 0x2222000000000000ull * (k + 1) + k;
                uint64_t got = call_level(state, (uint32_t)answers[a], gp);
                assert(got == (uint32_t)((on && !below[b]) ? answers[a] : -1));
                for (unsigned k = 0; k < 15; k++) assert(gp[k] == 0x2222000000000000ull * (k + 1) + k);
            }
    puts("ok");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='dm-totk-sw2-rs-') as tmp:
            work = Path(tmp)
            asm_path, c_path, exe = work / 'stub.s', work / 'test.c', work / 'test'
            asm_path.write_text(asm_src)
            c_path.write_text(c_src)
            comp = subprocess.run(['clang', '-arch', 'arm64', '-O1', '-Wall', '-Wextra', '-Werror', str(c_path), str(asm_path), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertEqual(run.stdout.strip(), 'ok')


if __name__ == '__main__':
    unittest.main()
