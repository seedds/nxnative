"""The pure-Python parts of dm/tools/lint_c.py: the baseline and its ratchet (a new finding fails, a fixed one still listed fails until --update shrinks it, and the
baseline may not grow over the base's), the compile database's rule for a source several Makefiles compile, and clang-tidy's output. No LLVM, Xcode or game files needed."""
import contextlib
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import lint_c as lint

REPO = lint.REPO
BASELINE = '''# clang-tidy findings of dm/host and dm/gfx per file and check
# python3 dm/tools/lint_c.py tidy --update. Made with LLVM 23.1.4.
# file\tcheck\tfindings
dm/gfx/vk/hle_vk.m\tclang-analyzer-unix.Malloc\t1
dm/host/hle_hid.c\tclang-analyzer-core.BitwiseShift\t2
'''
HID = ('dm/host/hle_hid.c', 'clang-analyzer-core.BitwiseShift')
VK = ('dm/gfx/vk/hle_vk.m', 'clang-analyzer-unix.Malloc')


class Baseline(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(dict(lint.parse_baseline(BASELINE)), {VK: 1, HID: 2})
        self.assertEqual(lint.baseline_llvm(BASELINE), '23.1.4')
        self.assertIsNone(lint.baseline_llvm('# no version\n'))

    def test_written_baseline_reads_back(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(lint, 'BASELINE', Path(d) / 'b.tsv'):
            lint.write_baseline({HID: 2, VK: 1}, 'LLVM 23.1.4')
            self.assertEqual(dict(lint.read_baseline()), {VK: 1, HID: 2})
            self.assertEqual(lint.baseline_llvm(lint.BASELINE.read_text()), '23.1.4')

    def test_same_counts_pass(self):
        self.assertEqual(lint.compare({HID: 2, VK: 1}, lint.parse_baseline(BASELINE)), ([], []))

    def test_growth_fails(self):
        base = lint.parse_baseline(BASELINE)
        worse, better = lint.compare({HID: 3, VK: 1}, base)
        self.assertEqual(worse, [(HID, 3, 2)]); self.assertEqual(better, [])
        new = ('dm/host/hle_os.c', 'clang-analyzer-core.NullDereference')   # a file and check the baseline does not list
        worse, _ = lint.compare({HID: 2, VK: 1, new: 1}, base)
        self.assertEqual(worse, [(new, 1, 0)])

    def test_shrink_is_reported(self):
        worse, better = lint.compare({HID: 1}, lint.parse_baseline(BASELINE))
        self.assertEqual(worse, [])
        self.assertEqual(better, [(VK, 0, 1), (HID, 1, 2)])

    def test_update_only_shrinks(self):
        base = lint.parse_baseline(BASELINE)
        new = ('dm/host/hle_os.c', 'clang-analyzer-core.NullDereference')
        self.assertEqual(dict(lint.shrink(base, {HID: 1, VK: 3, new: 1})), {HID: 1, VK: 1})   # lowered, never raised, nothing added
        self.assertEqual(dict(lint.shrink(base, {HID: 2})), {HID: 2})   # a fixed entry is dropped

    def test_partial_run_finds_nothing_fixed(self):
        # a file's findings also come from the sources that include it: checking some sources cannot tell a fixed one
        self.assertEqual(lint.compare({HID: 1}, lint.parse_baseline(BASELINE), partial=True), ([], []))


class Tidy(unittest.TestCase):
    """tidy's exit status and messages, with clang-tidy's output stubbed."""
    def run_tidy(self, findings, files=(), update=False, rebaseline=False):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 'compile_commands.json').write_text(json.dumps([{'file': str(REPO / 'dm/host/hle_hid.c')}, {'file': str(REPO / 'dm/gfx/vk/hle_vk.m')}]))
            (d / 'b.tsv').write_text(BASELINE)
            version = mock.Mock(stdout='LLVM version 23.1.4\n')
            args = mock.Mock(files=list(files), update=update, rebaseline=rebaseline, against=None, report=None, jobs=2)
            with mock.patch.multiple(lint, DB_DIR=d, BASELINE=d / 'b.tsv', llvm_tool=lambda name: name, tidy_one=lambda tool, f: (f, findings.get(lint.rel(f), []))), \
                 mock.patch.object(lint.subprocess, 'run', return_value=version), mock.patch.dict(lint.os.environ, {'GITHUB_STEP_SUMMARY': ''}), \
                 contextlib.redirect_stdout(io.StringIO()) as out:
                rc = lint.tidy(args)
                return rc, out.getvalue(), (d / 'b.tsv').read_text()

    def hid(self, n):
        return [('dm/host/hle_hid.c', 230 + i, 5, HID[1], 'Right operand is negative in left shift') for i in range(n)]

    def test_baseline_counts_pass(self):
        rc, out, _ = self.run_tidy({'dm/host/hle_hid.c': self.hid(2), 'dm/gfx/vk/hle_vk.m': [('dm/gfx/vk/hle_vk.m', 991, 137, VK[1], 'Use of memory after it is released')]})
        self.assertEqual(rc, 0, out)
        self.assertIn('0 file/check pairs above it, 0 below it', out)

    def test_new_finding_fails_and_is_listed_with_its_line(self):
        rc, out, _ = self.run_tidy({'dm/host/hle_hid.c': self.hid(3), 'dm/gfx/vk/hle_vk.m': [('dm/gfx/vk/hle_vk.m', 991, 137, VK[1], 'Use of memory after it is released')]})
        self.assertEqual(rc, 1)
        self.assertIn(f'dm/host/hle_hid.c: {HID[1]}: 3 findings, the baseline has 2', out)
        self.assertIn(f'::error file=dm/host/hle_hid.c,line=232,col=5::Right operand is negative in left shift [{HID[1]}] (3 in this file, the baseline has 2)', out)

    def test_fixed_finding_still_listed_fails(self):
        rc, out, _ = self.run_tidy({'dm/host/hle_hid.c': self.hid(2)})
        self.assertEqual(rc, 1)
        self.assertIn(f'::error file=dm/gfx/vk/hle_vk.m::{VK[1]}: 0 findings, the baseline still has 1: shrink it', out)

    def test_named_sources_report_nothing_fixed(self):
        rc, out, _ = self.run_tidy({'dm/host/hle_hid.c': self.hid(1)}, files=['dm/host/hle_hid.c'])
        self.assertEqual(rc, 0)
        self.assertNotIn('baseline still has', out)

    def test_compile_error_suppresses_fixed_and_refuses_baseline_writes(self):
        err = [('dm/gfx/vk/hle_vk.m', 29, 18, 'clang-diagnostic-incompatible-pointer-types', "incompatible pointer types passing 'os_unfair_lock *'")]
        rc, out, _ = self.run_tidy({'dm/host/hle_hid.c': self.hid(2), 'dm/gfx/vk/hle_vk.m': err})
        self.assertEqual(rc, 1)
        self.assertIn('clang-diagnostic-incompatible-pointer-types', out)
        self.assertNotIn('baseline still has', out)

        rc, out, written = self.run_tidy({'dm/host/hle_hid.c': self.hid(2), 'dm/gfx/vk/hle_vk.m': err}, update=True)
        self.assertEqual(rc, 1)
        self.assertIn('refusing --update', out)
        self.assertEqual(written, BASELINE)

        rc, out, written = self.run_tidy({'dm/host/hle_hid.c': self.hid(2), 'dm/gfx/vk/hle_vk.m': err}, rebaseline=True)
        self.assertEqual(rc, 1)
        self.assertIn('refusing --rebaseline', out)
        self.assertEqual(written, BASELINE)


class ClangTidyOutput(unittest.TestCase):
    def test_findings_in_linted_files_per_check(self):
        out = '\n'.join([
            f'{REPO}/dm/gfx/nvn/hle_nvn.c:1695:39: warning: Division by zero [clang-analyzer-core.DivideZero]',
            f'{REPO}/dm/gfx/nvn/hle_nvn.c:1690:5: note: Calling \'fps_step_cap\'',
            f'{REPO}/dm/host/hle_hid.c:303:54: warning: \'signed char\' to \'int\' conversion [bugprone-signed-char-misuse,cert-str34-c]',
            f'{REPO}/dm/host/hle_hid.c:10:1: warning: unused variable \'x\' [clang-diagnostic-unused-variable]',
            f'{REPO}/dm/host/hle_hid.c:11:1: error: unknown type name \'foo\' [clang-diagnostic-error]',
            f'{REPO}/dm/third_party/libvpx/vpx/vpx_decoder.h:5:1: warning: Dereference of null pointer [clang-analyzer-core.NullDereference]',
            '/Applications/Xcode.app/Contents/Developer/Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk/usr/include/stdio.h:1:1: warning: x [bugprone-foo]',
        ])
        self.assertEqual(lint.parse_diags(out), [
            ('dm/gfx/nvn/hle_nvn.c', 1695, 39, 'clang-analyzer-core.DivideZero', 'Division by zero'),
            ('dm/host/hle_hid.c', 303, 54, 'bugprone-signed-char-misuse', "'signed char' to 'int' conversion"),
            ('dm/host/hle_hid.c', 303, 54, 'cert-str34-c', "'signed char' to 'int' conversion"),
            ('dm/host/hle_hid.c', 11, 1, 'clang-diagnostic-error', "unknown type name 'foo'"),   # a parse error stays: the file was not fully checked
        ])

    def test_a_compile_error_with_a_flag_of_its_own_stays(self):
        line = f"{REPO}/dm/gfx/nvn/nvn_mtl.m:29:18: {{}}: incompatible pointer types passing 'os_unfair_lock *' [clang-diagnostic-incompatible-pointer-types]"
        self.assertEqual([f[3] for f in lint.parse_diags(line.format('error'))], ['clang-diagnostic-incompatible-pointer-types'])
        self.assertEqual(lint.parse_diags(line.format('warning')), [])

    def test_tidy_one_reports_nonzero_exit_without_linted_error(self):
        src = str(REPO / 'dm/host/hle_hid.c')
        unlinted_err = f"{REPO}/dm/host/gen/game_profile.h:3:1: error: unknown type name 'bad' [clang-diagnostic-error]\n"
        with mock.patch.object(lint.subprocess, 'run', return_value=mock.Mock(returncode=1, stdout=unlinted_err, stderr='Error while processing.\n')):
            _, out = lint.tidy_one('clang-tidy', src)
        self.assertEqual(out, [('dm/host/hle_hid.c', 1, 1, 'clang-diagnostic-error', unlinted_err.strip())])

        driver_err = "error: unknown argument: '-fbad' [clang-diagnostic-error]\n"
        with mock.patch.object(lint.subprocess, 'run', return_value=mock.Mock(returncode=1, stdout=driver_err, stderr='Error while processing.\n')):
            _, out = lint.tidy_one('clang-tidy', src)
        self.assertEqual(out, [('dm/host/hle_hid.c', 1, 1, 'clang-diagnostic-error', driver_err.strip())])

        linted_err = f"{REPO}/dm/host/hle_hid.c:9:2: error: bad ptr [clang-diagnostic-incompatible-pointer-types]\n"
        with mock.patch.object(lint.subprocess, 'run', return_value=mock.Mock(returncode=1, stdout=linted_err, stderr='Error while processing.\n')):
            _, out = lint.tidy_one('clang-tidy', src)
        self.assertEqual(out, [('dm/host/hle_hid.c', 9, 2, 'clang-diagnostic-incompatible-pointer-types', 'bad ptr')])


class CompileDatabase(unittest.TestCase):
    def test_compile_line(self):
        line = ('clang -O1 -g -Wall -Werror -fsanitize=thread -I../gfx/nvn/include -D DM_X=1 -isysroot /sdk -framework Metal -arch arm64 -c hle_hid.c ../gfx/vk/hle_vk.m '
                '-o dmhost -lz -L/opt/lib -Wl,-dead_strip')
        (e1, e2) = lint.entries(REPO / 'dm/host', line, '/other-sdk')
        self.assertEqual(e1['file'], str(REPO / 'dm/host/hle_hid.c'))
        self.assertEqual(e1['directory'], str(REPO / 'dm/host'))
        self.assertEqual(e1['arguments'], ['clang', '-O1', '-g', '-Wall', '-I../gfx/nvn/include', '-D', 'DM_X=1', '-isysroot', '/sdk', '-c', str(REPO / 'dm/host/hle_hid.c')])
        self.assertEqual(e2['file'], str(REPO / 'dm/gfx/vk/hle_vk.m'))
        self.assertEqual(lint.entries(REPO / 'dm/host', 'ar rcs libx.a a.o', ''), [])
        self.assertEqual(lint.entries(REPO / 'dm/host', 'clang -c x.c', '/sdk')[0]['arguments'][:3], ['clang', '-isysroot', '/sdk'])   # the SDK added when make gives none

    def test_first_command_of_a_source_wins_and_third_party_is_left_out(self):
        def e(f, flag): return {'directory': str(REPO), 'file': str(REPO / f), 'arguments': ['clang', flag, '-c', str(REPO / f)]}
        db = lint.merge_entries([e('dm/host/loader.c', '-DHOST'), e('dm/gfx/vk/hle_vk.m', '-DHOST'), e('dm/host/loader.c', '-DTEST'),
                                 e('dm/third_party/libvpx/vpx_dsp/x.c', '-DHOST'), e('dm/host/gen/profile.c', '-DHOST'), e('dm/host/tests/t_fs.c', '-DTEST')])
        self.assertEqual([(lint.rel(x['file']), x['arguments'][1]) for x in db],
                         [('dm/gfx/vk/hle_vk.m', '-DHOST'), ('dm/host/loader.c', '-DHOST'), ('dm/host/tests/t_fs.c', '-DTEST')])

    def test_dry_run_forces_serial_and_strips_ambient_make_env(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured['cmd'] = cmd
            captured['env'] = kwargs['env']
            return mock.Mock(stdout=(
                f"make[1]: Entering directory '{REPO / 'dm/host'}'\n"
                "clang -c ../third_party/spirv-cross/spirv_cfg.cpp\n"
                f"make[1]: Leaving directory '{REPO / 'dm/host'}'\n"
                "clang -c t_nvn.c\n"
            ))

        extra = {'MAKEFLAGS': '-j5 --no-print-directory', 'GNUMAKEFLAGS': '-j4', 'MFLAGS': '-w', 'MAKELEVEL': '2', 'KEEP_ME': '1'}
        with mock.patch.dict(lint.os.environ, extra), mock.patch.object(lint.subprocess, 'run', side_effect=fake_run):
            out = lint.dry_run('dm/gfx/tests', ['t_nvn'], lint.DEFAULT_GAME)
        self.assertIn('-j1', captured['cmd'])
        for k in ('MAKEFLAGS', 'GNUMAKEFLAGS', 'MFLAGS', 'MAKELEVEL'):
            self.assertNotIn(k, captured['env'])
        self.assertEqual(captured['env'].get('KEEP_ME'), '1')
        self.assertEqual(out, [
            (REPO / 'dm/host', 'clang -c ../third_party/spirv-cross/spirv_cfg.cpp'),
            (REPO / 'dm/gfx/tests', 'clang -c t_nvn.c'),
            (REPO / 'dm/gfx/tests', ''),
        ])

    def test_order_files_counts_included_inc_size(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            small_tu = d / 'nvn_mtl.m'
            big_inc = d / 'nvn_args.inc'
            med_tu = d / 'hle_nvn.c'
            big_inc.write_text('x' * 5000)
            small_tu.write_text('#include "nvn_args.inc"\n')
            med_tu.write_text('y' * 1000)
            self.assertEqual(lint.order_files([str(med_tu), str(small_tu)]), [str(small_tu), str(med_tu)])


class Against(unittest.TestCase):
    """--against: the baseline may not grow over the base's, unless LLVM_VERSION was raised."""
    WF = 'env:\n  LLVM_VERSION: {}\n'

    def run_against(self, base, old_baseline, old_llvm='23.1.4', new_llvm='23.1.4'):
        def git(*a):
            path = a[1].split(':', 1)[1]
            text = old_baseline if path.endswith('.tsv') else self.WF.format(old_llvm)
            return mock.Mock(returncode=0 if text is not None else 128, stdout=text or '', stderr='')
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'wf.yml').write_text(self.WF.format(new_llvm))
            with mock.patch.multiple(lint, git=git, REPO=Path(d), BASELINE=Path(d) / 'b.tsv', WORKFLOW='wf.yml'), contextlib.redirect_stdout(io.StringIO()) as out:
                return lint.against('base', base), out.getvalue()

    def test_same_or_smaller_passes(self):
        self.assertEqual(self.run_against({HID: 2, VK: 1}, BASELINE)[0], 0)
        self.assertEqual(self.run_against({HID: 1}, BASELINE)[0], 0)

    def test_growth_fails(self):
        rc, out = self.run_against({HID: 3, VK: 1}, BASELINE)
        self.assertEqual(rc, 1)
        self.assertIn(f'baseline grew: dm/host/hle_hid.c {HID[1]} 2 -> 3', out)
        self.assertEqual(self.run_against({HID: 2, VK: 1, ('dm/host/hle_os.c', 'x'): 1}, BASELINE)[0], 1)   # a new entry

    def test_raised_llvm_may_rewrite(self):
        self.assertEqual(self.run_against({HID: 9}, BASELINE, new_llvm='24.1.0')[0], 0)
        self.assertEqual(self.run_against({HID: 9}, BASELINE, old_llvm='24.1.0')[0], 1)   # a downgrade does not

    def test_no_baseline_at_base(self):
        self.assertEqual(self.run_against({HID: 9}, None)[0], 0)


class Toolchain(unittest.TestCase):
    def test_ci_downloads_the_llvm_the_baseline_was_made_with(self):
        wf = (REPO / '.github/workflows/lint-c.yml').read_text()
        m = re.search(r'^\s+LLVM_VERSION: (\d+\.\d+\.\d+)$', wf, re.M)
        if m is None: self.fail('lint-c.yml: no LLVM_VERSION')
        self.assertRegex(wf, r'(?m)^\s+LLVM_SHA256: [0-9a-f]{64}$')
        self.assertEqual(lint.baseline_llvm(lint.BASELINE.read_text()), m.group(1),
                         'dm/tools/lint_c_baseline.tsv was made with another LLVM than lint-c.yml downloads: run lint_c.py tidy --update with that release')


class Cache(unittest.TestCase):
    def test_parse_depfile_handles_continuations_and_escaped_spaces(self):
        dep = 'dep: a.c b.h \\\n  sub/with\\ space.h c.h\n'
        self.assertEqual(lint.parse_depfile(dep), ['a.c', 'b.h', 'sub/with space.h', 'c.h'])

    def test_cache_hits_and_invalidates_on_dep_or_config_change(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            src = d / 'foo.c'
            hdr = d / 'foo.h'
            src.write_text('#include "foo.h"\nint x;\n')
            hdr.write_text('int y;\n')
            cache_dir = d / 'cache'
            (d / '.clang-tidy').write_text('Checks: -*,bugprone-*\n')
            (d / 'b.tsv').write_text(
                '# Made with LLVM 23.1.4.\n'
                f'foo.c\t{HID[1]}\t1\n'
            )
            entry = {'directory': str(d), 'file': str(src), 'arguments': ['clang', '-c', str(src)]}
            (d / 'compile_commands.json').write_text(json.dumps([entry]))
            calls = []

            def fake_tidy(tool, f):
                calls.append(f)
                return f, [('foo.c', 2, 1, HID[1], 'msg')]

            def run_once():
                args = mock.Mock(files=[], update=False, rebaseline=False, against=None, report=None, cache_dir=str(cache_dir), jobs=1)
                version = mock.Mock(stdout='LLVM version 23.1.4\n')
                with mock.patch.multiple(lint, REPO=d, DB_DIR=d, BASELINE=d / 'b.tsv',
                                         llvm_tool=lambda name: name, tidy_one=fake_tidy,
                                         tu_deps=lambda e: [str(src.resolve()), str(hdr.resolve())],
                                         sdk_identity=lambda: 'sdk-1'), \
                     mock.patch.object(lint.subprocess, 'run', return_value=version), \
                     mock.patch.dict(lint.os.environ, {'GITHUB_STEP_SUMMARY': ''}), \
                     contextlib.redirect_stdout(io.StringIO()) as out:
                    return lint.tidy(args), out.getvalue()

            rc, out = run_once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(len(calls), 1)
            self.assertIn('0 hits, 1 misses', out)

            # Second run with unchanged source + header hits cache without invoking clang-tidy.
            rc, out = run_once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(len(calls), 1)
            self.assertIn('1 hits, 0 misses', out)

            # Modifying an included header invalidates the cached TU.
            hdr.write_text('int y = 1;\n')
            rc, out = run_once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(len(calls), 2)
            self.assertIn('0 hits, 1 misses', out)

            # Modifying .clang-tidy invalidates the cached TU.
            (d / '.clang-tidy').write_text('Checks: -*,misc-*\n')
            rc, out = run_once()
            self.assertEqual(rc, 0, out)
            self.assertEqual(len(calls), 3)
            self.assertIn('0 hits, 1 misses', out)

    def test_cache_shares_across_worktrees_and_invalidates_on_worktree_edit(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            cache_dir = root / 'shared-cache'
            wt1, wt2 = root / 'wt1', root / 'wt2'
            for wt in (wt1, wt2):
                (wt / 'dm/host').mkdir(parents=True)
                (wt / 'dm/host/foo.c').write_text('#include "foo.h"\nint x;\n')
                (wt / 'dm/host/foo.h').write_text('int y;\n')
                (wt / '.clang-tidy').write_text('Checks: -*,bugprone-*\n')
                (wt / 'b.tsv').write_text(f'# Made with LLVM 23.1.4.\ndm/host/foo.c\t{HID[1]}\t1\n')
                src = (wt / 'dm/host/foo.c').resolve()
                entry = {'directory': str((wt / 'dm/host').resolve()), 'file': str(src), 'arguments': ['clang', f'-I{(wt / "dm/host").resolve()}', '-c', str(src)]}
                (wt / 'compile_commands.json').write_text(json.dumps([entry]))

            calls = []

            def run_in(wt):
                src = (wt / 'dm/host/foo.c').resolve()
                hdr = (wt / 'dm/host/foo.h').resolve()
                args = mock.Mock(files=[], update=False, rebaseline=False, against=None, report=None, cache_dir=str(cache_dir), jobs=1)
                version = mock.Mock(stdout='LLVM version 23.1.4\n')

                def fake_tidy(tool, f):
                    calls.append((wt.name, f))
                    return f, [('dm/host/foo.c', 2, 1, HID[1], 'msg')]

                with mock.patch.multiple(lint, REPO=wt, DB_DIR=wt, BASELINE=wt / 'b.tsv',
                                         llvm_tool=lambda name: name, tidy_one=fake_tidy,
                                         tu_deps=lambda e: [str(src), str(hdr)],
                                         sdk_identity=lambda: 'sdk-1'), \
                     mock.patch.object(lint.subprocess, 'run', return_value=version), \
                     mock.patch.dict(lint.os.environ, {'GITHUB_STEP_SUMMARY': ''}), \
                     contextlib.redirect_stdout(io.StringIO()) as out:
                    return lint.tidy(args), out.getvalue()

            rc, out = run_in(wt1)
            self.assertEqual(rc, 0, out)
            self.assertEqual(len(calls), 1)
            self.assertIn('0 hits, 1 misses', out)

            # Second worktree with identical files hits the shared cache without invoking clang-tidy.
            rc, out = run_in(wt2)
            self.assertEqual(rc, 0, out)
            self.assertEqual(len(calls), 1)
            self.assertIn('1 hits, 0 misses', out)

            # Editing the header in wt2 invalidates wt2's cache lookup (resolving deps against wt2, not wt1).
            (wt2 / 'dm/host/foo.h').write_text('int y = 2;\n')
            rc, out = run_in(wt2)
            self.assertEqual(rc, 0, out)
            self.assertEqual(len(calls), 2)
            self.assertIn('0 hits, 1 misses', out)

    def test_compile_error_is_not_cached(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            src = d / 'foo.c'
            src.write_text('bad x;\n')
            cache_dir = d / 'cache'
            (d / '.clang-tidy').write_text('Checks: -*,bugprone-*\n')
            (d / 'b.tsv').write_text('# Made with LLVM 23.1.4.\n')
            entry = {'directory': str(d), 'file': str(src), 'arguments': ['clang', '-c', str(src)]}
            (d / 'compile_commands.json').write_text(json.dumps([entry]))
            calls = []

            def fake_tidy(tool, f):
                calls.append(f)
                return f, [('foo.c', 1, 1, 'clang-diagnostic-error', "unknown type name 'bad'")]

            def run_once():
                args = mock.Mock(files=[], update=False, rebaseline=False, against=None, report=None, cache_dir=str(cache_dir), jobs=1)
                version = mock.Mock(stdout='LLVM version 23.1.4\n')
                with mock.patch.multiple(lint, REPO=d, DB_DIR=d, BASELINE=d / 'b.tsv',
                                         llvm_tool=lambda name: name, tidy_one=fake_tidy,
                                         tu_deps=lambda e: [str(src.resolve())],
                                         sdk_identity=lambda: 'sdk-1'), \
                     mock.patch.object(lint.subprocess, 'run', return_value=version), \
                     mock.patch.dict(lint.os.environ, {'GITHUB_STEP_SUMMARY': ''}), \
                     contextlib.redirect_stdout(io.StringIO()) as out:
                    return lint.tidy(args), out.getvalue()

            rc, _ = run_once()
            self.assertEqual(rc, 1)
            rc, _ = run_once()
            self.assertEqual(rc, 1)
            self.assertEqual(len(calls), 2)


if __name__ == '__main__':
    unittest.main()
