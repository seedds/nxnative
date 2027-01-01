"""Compute containment: helper propagation, barrier exclusion, attributable hits and legitimate cumulative budgets. GPU inputs are bounded even without containment."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import dmsh_abi as abi   # noqa: E402
import dmsh_rewrite as rewrite   # noqa: E402

HEADER = '#include <metal_stdlib>\nusing namespace metal;\n'
ARGS = 'struct Args { device uint* buf [[id(0)]]; };\n'
SPIN = HEADER + ARGS + '''
static inline uint wait_flag(device uint* q)
{
    uint i = 0u;
    do
    {
        if (atomic_load_explicit((device atomic_uint*)q, memory_order_relaxed)) break;
        atomic_thread_fence(mem_flags::mem_device, memory_order_seq_cst, thread_scope_device);
        i++;
    } while (i < 65536u);
    return i;
}
static inline uint wrapper(device uint* q)
{
    return wait_flag(q);
}
kernel void main0(constant Args& a [[buffer(0)]])
{
    uint i = wrapper(a.buf);
    atomic_fetch_add_explicit((device atomic_uint*)&a.buf[1], 1u, memory_order_relaxed);
    atomic_fetch_max_explicit((device atomic_uint*)&a.buf[2], i, memory_order_relaxed);
    atomic_fetch_min_explicit((device atomic_uint*)&a.buf[3], i, memory_order_relaxed);
}
'''
HEALTHY = HEADER + ARGS + '''
kernel void main0(constant Args& a [[buffer(0)]], uint tid [[thread_index_in_threadgroup]])
{
    if (tid != 0u) return;
    uint bound = a.buf[0] == 2u ? 512u : 256u;
    uint sum = 0u;
    for (uint i = 0u; i < bound; i++)
    {
        for (uint j = 0u; j < bound; j++)
        {
            sum++;
        }
    }
    a.buf[4] = sum;
}
'''
BARRIER = HEADER + ARGS + '''
static inline void arrive()
{
    threadgroup_barrier(mem_flags::mem_threadgroup);
}
kernel void main0(constant Args& a [[buffer(0)]], uint tid [[thread_index_in_threadgroup]])
{
    uint count = 0u;
    for (uint i = 0u; i < 300u + tid; i++)
    {
        atomic_thread_fence(mem_flags::mem_device, memory_order_seq_cst, thread_scope_device);
    }
    for (uint i = 0u; i < 2048u; i++)
    {
        arrive();
        count++;
    }
    a.buf[8u + tid] = count;
}
'''


class ComputeLoops(unittest.TestCase):
    def test_helpers_and_loop_free_wrappers_carry_state(self):
        out, sites = rewrite.compute_loops(SPIN)
        self.assertEqual([(s['site'], s['function'], s['barrier']) for s in sites], [(1, 'wait_flag', False)])
        self.assertIn('wrapper(device uint* q, device dm_loop_state& dm_loop)', out)
        self.assertIn('wait_flag(q, dm_loop)', out)
        self.assertIn('wrapper(a.buf, dm_loop)', out)
        self.assertEqual(out.count('uint dm_lg = 0u;'), 1)
        self.assertIn('static __attribute__((noinline)) uint dm_lg_read_abort(device atomic_uint* abort)', out)
        self.assertIn('return atomic_load_explicit(abort, memory_order_relaxed);', out)
        self.assertIn(f'(n & {rewrite.LOOP_ABORT_EVERY - 1}u) != 0u || dm_lg_read_abort(s.abort) == 0u', out)

    def test_all_loop_forms_and_nested_calls_in_conditions(self):
        src = SPIN.replace('uint i = wrapper(a.buf);', '''uint i = 0u;
    while (wrapper(a.buf) != 0u)
    {
        i++;
    }
    for (;;)
    {
        break;
    }''')
        out, sites = rewrite.compute_loops(src)
        self.assertEqual(len(sites), 3)
        self.assertIn('while ((wrapper(a.buf, dm_loop) != 0u) && dm_lg_go', out)
        self.assertIn('for (;(true) && dm_lg_go', out)
        self.assertIn('} while ((i < 65536u) && dm_lg_go', out)

    def test_barriers_through_helpers_disable_only_abort_reads(self):
        src = SPIN.replace('uint i = 0u;', 'uint i = 0u;\n    threadgroup_barrier(mem_flags::mem_threadgroup);', 1)
        src = src.replace('uint i = wrapper(a.buf);', 'uint i = 0u;\n    while (i < 8u)\n    {\n        i += wrapper(a.buf);\n    }')
        out, sites = rewrite.compute_loops(src)
        self.assertFalse(sites[0]['barrier'])   # barrier outside wait_flag's loop
        self.assertTrue(sites[1]['barrier'])    # main0's loop calls it through wrapper
        self.assertIn('while ((i < 8u) && dm_lg_cap(dm_lg_b2', out)
        self.assertIn('{ uint dm_lg_b2 = 0u; while', out)

    def test_barrier_budgets_reset_at_each_loop_entry(self):
        src = BARRIER.replace('for (uint i = 0u; i < 2048u; i++)', 'do').replace('    a.buf[8u + tid] = count;', '    while (count < 2048u);\n    a.buf[8u + tid] = count;')
        out, sites = rewrite.compute_loops(src)
        self.assertEqual([s['barrier'] for s in sites], [False, True])
        self.assertIn('{ uint dm_lg_b2 = 0u; do', out)
        self.assertIn('while ((count < 2048u) && dm_lg_cap(dm_lg_b2', out)
        self.assertIn('/* dm_loop_site 2: main0 */); }', out)

    def test_barrier_calls_in_loop_headers_get_private_budgets(self):
        src = BARRIER.replace('i < 2048u; i++', '(arrive(), i < 2048u); i++').replace('        arrive();', '')
        out, sites = rewrite.compute_loops(src)
        self.assertEqual([s['barrier'] for s in sites], [False, True])
        self.assertIn('dm_lg_cap(dm_lg_b2', out)

    def test_other_stages_and_loop_free_compute_are_unchanged(self):
        for src in (HEALTHY.replace('kernel void', 'fragment void'), HEADER + 'kernel void main0()\n{\n}\n'):
            self.assertEqual(rewrite.compute_loops(src), (src, []))

    def test_reserved_slot_and_unknown_loop_fail(self):
        with self.assertRaisesRegex(ValueError, 'taken'):
            rewrite.compute_loops(SPIN.replace('buffer(0)', f'buffer({abi.LOOP_SLOT})'))
        with self.assertRaisesRegex(ValueError, 'unknown loop'):
            rewrite.compute_loops(HEALTHY.replace('for (uint i = 0u; i < bound; i++)', 'for (uint i : bound)'))

    def test_compact_matrix_helper_loops_and_comments(self):
        src = SPIN.replace('uint i = 0u;', 'uint i = 0u;\n    // for (;;) is a comment\n    for (uint j=0u; j<2u; j++) { i += j; }', 1)
        out, sites = rewrite.compute_loops(src)
        self.assertEqual(len(sites), 2)
        self.assertIn('for (uint j=0u;(j<2u) && dm_lg_go', out)
        self.assertIn('// for (;;) is a comment', out)

    def test_proven_short_do_while_true_loop_skips_guard(self):
        short_loop = HEADER + ARGS + '''
kernel void main0(constant Args& a [[buffer(0)]])
{
    uint _9 = a.buf[0];
    uint _10 = min(_9, 64u);
    int _11 = 0;
    if (_10 > 0u)
    {
        do
        {
            a.buf[1] += uint(_11);
            int _12 = _11 + 1;
            _11 = _12;
            bool _13 = uint(_12) >= _10;
            if (_13)
            {
                break;
            }
        } while (true);
    }
}
'''
        self.assertEqual(rewrite.compute_loops(short_loop), (short_loop, []))
        # Also handles uint(_10) on RHS of >= (int bound clamped with min)
        int_bound = short_loop.replace('uint _10 = min(_9, 64u);', 'int _10 = int(min(_9, 64u));').replace('_10 > 0u', '_10 > 0').replace('>= _10;', '>= uint(_10);')
        self.assertEqual(rewrite.compute_loops(int_bound), (int_bound, []))
        # Bound >= LOOP_ABORT_EVERY (1024) stays guarded
        long_loop = short_loop.replace('64u', str(rewrite.LOOP_ABORT_EVERY) + 'u')
        _, sites = rewrite.compute_loops(long_loop)
        self.assertEqual(len(sites), 1)
        # Continue inside loop stays guarded
        with_cont = short_loop.replace('a.buf[1] += uint(_11);', 'if (_11 == 3) { continue; }\n            a.buf[1] += uint(_11);')
        _, sites = rewrite.compute_loops(with_cont)
        self.assertEqual(len(sites), 1)
        # Outer loop with nested short inner loop: outer stays guarded, short inner loop skips guard and charges dm_lg_add
        nested = short_loop.replace('a.buf[1] += uint(_11);', 'for (uint k = 0u; k < 2u; k++) { a.buf[1] += k; }')
        out_n, sites = rewrite.compute_loops(nested)
        self.assertEqual(len(sites), 1)
        self.assertIn('dm_lg_add(dm_lg, dm_loop, 2u);', out_n)
        # Nested loop with bound >= LOOP_ABORT_EVERY stays guarded
        nested_long = short_loop.replace('a.buf[1] += uint(_11);', f'for (uint k = 0u; k < {rewrite.LOOP_ABORT_EVERY}u; k++) {{ a.buf[1] += k; }}')
        _, sites = rewrite.compute_loops(nested_long)
        self.assertEqual(len(sites), 2)

    def test_nested_short_do_while_negated_cond_and_loop_free_helper(self):
        # Mirrors UE4 GI ray-triangle inner loops: nested inside an unbounded outer loop, calling a loop-free helper,
        # bounded by `as_type<int>(x) & 255` with `bool cmp = uint(next) >= uint(bound); cond = !cmp; } while (cond);`
        src = HEADER + ARGS + '''
static inline float helper_read(device uint* p, uint i)
{
    return as_type<float>(p[i]);
}
kernel void main0(constant Args& a [[buffer(0)]])
{
    uint _10 = a.buf[0];
    bool _11 = true;
    do
    {
        float _12 = helper_read(a.buf, _10);
        int _13 = as_type<int>(_12) & 255;
        int _14 = 0;
        bool _15 = false;
        do
        {
            int _16 = _14;
            a.buf[1] += uint(helper_read(a.buf, uint(_16)));
            int _17 = _16 + 1;
            _14 = _17;
            bool _18 = uint(_17) >= uint(_13);
            _15 = !_18;
        } while (_15);
        _10--;
        _11 = _10 != 0u;
    } while (_11);
}
'''
        out, sites = rewrite.compute_loops(src)
        self.assertEqual(len(sites), 1)
        self.assertIn('} while (_15); dm_lg_add(dm_lg, dm_loop, uint(_14) - 1u); }', out)
        self.assertIn('} while ((_11) && dm_lg_go(dm_lg, dm_loop, 1u)', out)
        # If the outer loop contains a barrier, the inner loop MUST stay guarded so barrier budgets remain uniform.
        with_barrier = src.replace('_10--;', 'threadgroup_barrier(mem_flags::mem_threadgroup);\n        _10--;')
        _, sites_b = rewrite.compute_loops(with_barrier)
        self.assertEqual(len(sites_b), 2)
        # If _14 is declared OUTSIDE the outer loop (not re-initialized per outer iteration), inner loop MUST stay guarded.
        outer_iv = src.replace('    bool _11 = true;\n    do\n    {', '    int _14 = 0;\n    bool _11 = true;\n    do\n    {').replace('        int _14 = 0;\n', '')
        _, sites_o = rewrite.compute_loops(outer_iv)
        self.assertEqual(len(sites_o), 2)
        # If _14 is initialized only in a closed sibling block (not the enclosing scope of `do`), inner loop MUST stay guarded.
        closed_iv = src.replace('    bool _11 = true;\n    do\n    {', '    int _14 = 500;\n    bool _11 = true;\n    do\n    {').replace('        int _14 = 0;\n', '        if (_10 == 0u) { int _14 = 0; }\n')
        _, sites_c = rewrite.compute_loops(closed_iv)
        self.assertEqual(len(sites_c), 2)
        # If an early `break` precedes `_14 = _17`, post-loop `_14` cannot give exact back-edge accounting without underflow; keep guard.
        early_brk = src.replace('            int _16 = _14;\n', '            if (_13 == 0) { break; }\n            int _16 = _14;\n')
        _, sites_eb = rewrite.compute_loops(early_brk)
        self.assertEqual(len(sites_eb), 2)
        # Non-zero c0 and step > 1 charge exact taken back-edges `((uint(iv) - c0) / step) - 1u`.
        stepped = src.replace('int _14 = 0;', 'int _14 = 2;').replace('_16 + 1;', '_16 + 3;')
        out_st, sites_st = rewrite.compute_loops(stepped)
        self.assertEqual(len(sites_st), 1)
        self.assertIn('dm_lg_add(dm_lg, dm_loop, ((uint(_14) - 2u) / 3u) - 1u);', out_st)
        # A helper taking a non-const `thread T&` could mutate loop state; keep inner loop guarded.
        ref_helper = src.replace('static inline float helper_read(device uint* p, uint i)', 'static inline float helper_read(device uint* p, thread int& i)').replace('uint(_16)', '_16')
        _, sites_rh = rewrite.compute_loops(ref_helper)
        self.assertEqual(len(sites_rh), 2)

    def test_nested_for_loop_exact_accounting_and_early_break_guard(self):
        # Nested `for` loop with early `break` MUST keep its guard rather than charging its static upper bound.
        for_break = HEADER + ARGS + '''
kernel void main0(constant Args& a [[buffer(0)]])
{
    uint outer = a.buf[0];
    for (uint i = 0u; i < outer; i++)
    {
        for (uint j = 0u; j < 1023u; j++)
        {
            if (a.buf[1] == 0u) { break; }
            a.buf[2] += j;
        }
    }
}
'''
        out_fb, sites_fb = rewrite.compute_loops(for_break)
        self.assertEqual(len(sites_fb), 2)
        self.assertNotIn('dm_lg_add', out_fb)
        # Nested `for` loop with dynamic SSA bound and no `break` charges exact runtime count, not the static upper bound.
        for_dyn = HEADER + ARGS + '''
kernel void main0(constant Args& a [[buffer(0)]])
{
    uint outer = a.buf[0];
    uint _10 = min(a.buf[1], 1023u);
    for (uint i = 0u; i < outer; i++)
    {
        for (uint j = 0u; j < _10; j++)
        {
            a.buf[2] += j;
        }
    }
}
'''
        out_fd, sites_fd = rewrite.compute_loops(for_dyn)
        self.assertEqual(len(sites_fd), 1)
        self.assertIn('dm_lg_add(dm_lg, dm_loop, uint(_10));', out_fd)
        # Non-SSA dynamic bound expression keeps the guard (cannot safely re-evaluate after loop body).
        for_expr = for_dyn.replace('uint _10 = min(a.buf[1], 1023u);\n', '').replace('j < _10;', 'j < min(a.buf[1],1023u);')
        _, sites_fe = rewrite.compute_loops(for_expr)
        self.assertEqual(len(sites_fe), 2)
        # Constant zero-trip nested `for` loop skips guard without emitting dm_lg_add.
        for_zero = for_break.replace('j < 1023u', 'j < 0u').replace('if (a.buf[1] == 0u) { break; }\n', '')
        out_fz, sites_fz = rewrite.compute_loops(for_zero)
        self.assertEqual(len(sites_fz), 1)
        self.assertNotIn('dm_lg_add', out_fz)

    def test_proven_short_for_and_counted_do_while_skip_guard(self):
        # Counted `for` loop with proven < 1024 bound skips guard completely
        short_for = HEADER + ARGS + '''
kernel void main0(constant Args& a [[buffer(0)]])
{
    uint _9 = a.buf[0];
    uint _10 = min(_9, 64u);
    for (uint i = 0u; i < _10; i++)
    {
        a.buf[1] += i;
    }
}
'''
        self.assertEqual(rewrite.compute_loops(short_for), (short_for, []))
        # Counted `do { ... } while (next < bound);` skips guard completely
        short_do = HEADER + ARGS + '''
kernel void main0(constant Args& a [[buffer(0)]])
{
    uint _9 = a.buf[0];
    uint _10 = min(_9, 32u);
    int _11 = 0;
    do
    {
        a.buf[1] += uint(_11);
        int _12 = _11 + 1;
        _11 = _12;
    } while (uint(_12) < _10);
}
'''
        self.assertEqual(rewrite.compute_loops(short_do), (short_do, []))
        # Comparing iv before `iv = inc_v` reads the pre-increment value (+1 iteration) and must stay guarded
        pre_asg_cmp = HEADER + ARGS + f'''
kernel void main0(constant Args& a [[buffer(0)]])
{{
    int _11 = 0;
    do
    {{
        a.buf[1] += uint(_11);
        int _12 = _11 + 1;
        bool _13 = uint(_11) < {rewrite.LOOP_ABORT_EVERY - 1}u;
        _11 = _12;
        if (!_13)
        {{
            break;
        }}
    }} while (true);
}}
'''
        _, sites = rewrite.compute_loops(pre_asg_cmp)
        self.assertEqual(len(sites), 1)
        # Mixed short + unbounded top-level loops in main0: short loop skips guard, unbounded loop stays guarded
        mixed = HEADER + ARGS + '''
kernel void main0(constant Args& a [[buffer(0)]])
{
    for (uint i = 0u; i < 16u; i++)
    {
        a.buf[1] += i;
    }
    uint k = 0u;
    while (a.buf[k] != 0u)
    {
        k++;
    }
}
'''
        out, sites = rewrite.compute_loops(mixed)
        self.assertEqual(len(sites), 1)
        self.assertIn('for (uint i = 0u; i < 16u; i++)', out)
        self.assertIn('while ((a.buf[k] != 0u) && dm_lg_go', out)
        # Modifying induction variable inside `for` body stays guarded
        mutated_for = short_for.replace('a.buf[1] += i;', 'i = 0u;\n        a.buf[1] += i;')
        _, sites = rewrite.compute_loops(mutated_for)
        self.assertEqual(len(sites), 1)

    def test_overflow_and_narrowing_bounds_keep_loop_guard(self):
        tmpl = HEADER + ARGS + '''
kernel void main0(constant Args& a [[buffer(0)]], uint tid [[thread_position_in_grid]])
{
%(setup)s
    int _13 = 0;
    do
    {
        a.buf[1] += uint(_13);
        int _14 = _13 + 1;
        _13 = _14;
        bool _15 = uint(_14) >= uint(_12);
        if (_15)
        {
            break;
        }
    } while (true);
}
'''
        cases = (
            ('mul_overflow_min', '    int _10 = int(tid) & 65535;\n    int _11 = _10 * 65536;\n    int _12 = min(_11, 64);'),
            ('short_narrow_min', '    int _10 = int(tid) & 65535;\n    int _11 = int(short(_10));\n    int _12 = min(_11, 64);'),
            ('uint_to_int_min', '    uint _10 = a.buf[0];\n    int _11 = int(_10);\n    int _12 = min(_11, 64);'),
            ('max_add_overflow_min', '    int _10 = max(int(tid), 0);\n    int _11 = _10 + 1;\n    int _12 = min(_11, 64);'),
        )
        for name, setup in cases:
            with self.subTest(name):
                _, sites = rewrite.compute_loops(tmpl % {'setup': setup})
                self.assertEqual(len(sites), 1)

    @unittest.skipUnless(os.environ.get('DMSH_TEST_GPU') == '1' and shutil.which('xcrun'), 'set DMSH_TEST_GPU=1')
    def test_gpu_host_attribution_and_legitimate_budgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def build(name, src, cap):
                with patch.object(rewrite, 'LOOP_CAP', cap): out, _ = rewrite.compute_loops(src)
                source, air, lib = (root / f'{name}.{ext}' for ext in ('metal', 'air', 'metallib'))
                source.write_text(out)
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-std=metal3.2', '-c', '-O1', f'-fmodules-cache-path={root / "modules"}', str(source), '-o', str(air)], check=True, capture_output=True)
                subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(air), '-o', str(lib)], check=True, capture_output=True)
                return lib
            spin, healthy, barrier = build('spin', SPIN, 1 << 14), build('healthy', HEALTHY, rewrite.LOOP_CAP), build('barrier', BARRIER, 2048)
            subprocess.run(['make', '-C', str(TOOLS.parent / 'tests'), 'GAME=040041E0212AE000', 't_compute_loops'], check=True, capture_output=True)
            for thread in ('0', '1'):
                env = dict(os.environ, DM_NVN_ENC_THREAD=thread, DM_NVN_DISPATCH_BARRIER='full', MTL_DEBUG_LAYER='1')
                run = subprocess.run([str(TOOLS.parent / 'tests/t_compute_loops'), str(spin), str(healthy), str(barrier)], env=env, capture_output=True, text=True, timeout=60)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                log = run.stdout + run.stderr
                self.assertEqual(log.count('[RED] loop cap hit:'), 3, log)
                self.assertIn('kernel 1111111111111111, loop site 1', log)
                self.assertIn('kernel 2222222222222222, loop site 1', log)
                self.assertIn('kernel 3333333333333333, loop site 2', log)
                print(log)


if __name__ == '__main__': unittest.main()
