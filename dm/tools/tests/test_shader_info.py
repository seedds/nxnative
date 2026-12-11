#!/usr/bin/env python3
# dm/tools/shader_info.py: one built shader's report from a shader map and its library, a build's folder or a packed image - the bindings with their kinds and registers, the image
# atomics, the control size from the reflection's c1, the driver reads, the files the library holds and the stamp; a map outside the profile (--map: a packed Mac app's); a key that
# is not in the map or not a key, a library without the shader; and the MSL readers (--msl, --grep, --ops), which an app's image, carrying no sources, refuses in one line
import contextlib, importlib.util, io, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('shader_info', REPO / 'dm/tools/shader_info.py')
assert spec is not None and spec.loader is not None
si = importlib.util.module_from_spec(spec); spec.loader.exec_module(si)   # which puts dm/tools and dm/games on sys.path
import game, shader_lib

ID = '0100000000F0F000'   # a title ID no profile in the repository has: DM_GAMES_DIR finds this one
KEY, KEY_NOC1, KEY_EMPTYP = '03884381f8b88672', '7629d857a0a93833', '805f2de96bd6d78d'
KEY_DRV, KEY_ABSENT = '5d3f9a0c7b1e2f48', 'fa3033d05c0a41d6'   # the first reads both driver banks; the last: in the map, in no library
DRV_READS = {'0': {'vec4_offsets': [1296, 1312, 1328], 'dynamic': False}, '2': {'vec4_offsets': [16], 'dynamic': True}}   # dmsh_reflect.drv_reads: a bank's offsets, and a computed index
CHAIN, LIB = '0123456789ab', 'b-0123456789ab'
SRC, OTHER_SRC = '/base/gameresources_003.patch#generated/nx/computedof_cs.sb#GLSLC@0x0', '/addon/dlc1.pack#CS@0x40'
MAP = ('# kind: evidence  Test shaders\npackage\tindex\tstage\tdm_ctl_sha16\tsource\n'
       f'cs_base.bin\t12\tcompute\t{KEY}\t{SRC}\n'
       f'ps_base.bin\t2\tpixel\t{KEY_NOC1}\t/Lib/ps.bin#PS@0x10\n'              # a pixel shader the build gave no c1
       f'cs_base.bin\t3\tcompute\t{KEY_EMPTYP}\t/Lib/cs_lut.bin#CSLUT@0x20\n'   # one with an empty c1
       f'cs_base.bin\t7\tcompute\t{KEY_DRV}\t/Lib/cs_lut.bin#CSLUT@0x30\n'      # one that reads the driver segments at run time
       f'vs_base.bin\t0\tvertex\t{KEY_ABSENT}\t/Lib/vs.bin#VS@0x0\n')
OTHER_MAP = f'package\tindex\tstage\tdm_ctl_sha16\tsource\ncs_addon.bin\t3\tcompute\t{KEY}\t{OTHER_SRC}\n'   # as a packed app's Resources/dm/shader_map.tsv names it
STAMP = f'# the game and the profile inputs this library was built from (dm/gfx/tools/dmsh_chain.py inputs)\ngame\t{ID}\ninputs\t6e4b22d6c34c\n'
C1 = bytes(range(256)) * 2   # the control section: 512 bytes, as hex in the reflection
MSL = (b'#include <metal_stdlib>\nusing namespace metal;\n'
       b'// one texture read, one image write; the byte after the colon is not UTF-8: \xff\n'
       b'kernel void main0(texture2d<float> tex0 [[texture(0)]], texture2d<float, access::write> img1 [[texture(1)]], uint2 gid [[thread_position_in_grid]])\n'
       b'{\n    float4 c = tex0.read(gid);\n    img1.write(c, gid);\n}\n')
LINES = MSL.decode('utf-8', 'replace').splitlines()   # the source as the tool reads it: the bad byte replaced


def numbered(lines):
    """These MSL lines as --msl prints them, each with its line number"""
    return ''.join(f'    {n}: {l}\n' for n, l in enumerate(lines, 1))


def reflection(key, **over):
    """A <key>_b.json as dmsh_build.py's finish writes it: a compute shader with a binding of each kind the report names"""
    return {'key': f'{key}_b', 'route': 'B', 'chain': CHAIN, 'dm_ctl': key, 'source': 'cs_base.bin#12', 'pc_paired': SRC, 'stage': 'cs', 'entry': 'main0',
            'msl_entry_kind': 'kernel', 'threadgroup_size': [8, 8, 1], 'c1': C1.hex(), 'notes': [], 'drv_reads': {}, 'drv_unfillable': [],
            'bindings': [{'msl_name': 'cp_c4', 'msl_type': 'constant _16*', 'arg_id': 0, 'kind': 'cbuf', 'reg': 1, 'fixed': 8},
                         {'msl_name': 'cp_c1', 'msl_type': 'constant _16*', 'arg_id': 1, 'kind': 'c1', 'bank': 1},
                         {'msl_name': 'fp_s0', 'msl_type': 'constant _48*', 'arg_id': 2, 'kind': 'sbuf', 'index': 0, 'reg': 0, 'rw': True},
                         {'msl_name': 'tex0', 'msl_type': 'texture2d<float>', 'arg_id': 3, 'kind': 'tex', 'reg': 0},
                         {'msl_name': 'tex0Smplr', 'msl_type': 'sampler', 'arg_id': 4, 'kind': 'samp_tex', 'reg': 0},
                         {'msl_name': 'img0_i', 'msl_type': 'texture2d<float, access::read_write>', 'arg_id': 5, 'kind': 'img', 'reg': 0, 'atomic': True},
                         {'msl_name': 'img1', 'msl_type': 'texture2d<float, access::write>', 'arg_id': 6, 'kind': 'img', 'reg': 1},
                         {'msl_name': 'tex0Smplr_border', 'msl_type': 'sampler', 'arg_id': 7, 'kind': 'samp_tex', 'reg': 0, 'border_bit': 0},
                         {'msl_name': 'dm_border', 'msl_type': 'constant dm_border_t*', 'arg_id': 8, 'kind': 'border'}],
            'vertex_inputs': [], 'raster': {}, 'vs_pad': [], **over}


REFL = {KEY: reflection(KEY), KEY_EMPTYP: reflection(KEY_EMPTYP, c1=''), KEY_DRV: reflection(KEY_DRV, drv_reads=DRV_READS),
        KEY_NOC1: reflection(KEY_NOC1, stage='ps', msl_entry_kind='fragment', threadgroup_size=None, bindings=[])}
del REFL[KEY_NOC1]['c1']


def report(lib, package='cs_base.bin', index=12, src=SRC, sources=True):
    """The report's lines for KEY from the library lib, by the row of the profile's map (or of another map's); sources: whether the library carries its MSL"""
    return [f'key {KEY}  stage compute (cs)  {src}',
            f'  map {package}[{index}]; control 512 bytes',
            '  entry main0 (kernel); thread group 8x8x1',
            '  textures 1, images 2, image atomics yes (reg 0)',
            '  bindings (9):',
            '     0: cbuf  reg 1  constant _16*',
            '     1: c1  bank 1  constant _16*',
            '     2: sbuf  reg 0  index 0  constant _48*  (written)',
            '     3: tex  reg 0  texture2d<float>',
            '     4: samp_tex  reg 0  sampler',
            '     5: img  reg 0  texture2d<float, access::read_write>  (atomics)',
            '     6: img  reg 1  texture2d<float, access::write>',
            '     7: samp_tex  reg 0  sampler  (border twin)',
            '     8: border  constant dm_border_t*',
            '  driver reads: none',
            f'  library {lib} (chain {CHAIN}; stamp game {ID} inputs 6e4b22d6c34c)',
            f'  files {KEY}_b.metallib, {KEY}_b.metal, {KEY}_b.json in the library' if sources else
            f'  files {KEY}_b.metallib, {KEY}_b.json in the library; no {KEY}_b.metal (an app\'s image leaves the sources out)']


def no_sources(key):
    """The [RED] line --msl, --grep and --ops end on for a library that carries no MSL sources"""
    return f'[RED] {key}: this library carries no MSL sources (an app\'s image leaves them out): pass the build\'s library with --lib'


class ShaderInfo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); t = Path(tmp.name)
        self.games = t / 'games'; prof = self.games / ID; prof.mkdir(parents=True)
        (prof / 'game.tsv').write_text(f'title_id\t{ID}\nname\tTest\n'); (prof / 'shader_map.tsv').write_text(MAP)
        self.other_map = t / 'Resources/dm/shader_map.tsv'; self.other_map.parent.mkdir(parents=True); self.other_map.write_text(OTHER_MAP)
        files = {f'{k}_b.json': json.dumps(r).encode() for k, r in REFL.items()}
        files.update({f'{KEY}_b.metal': MSL, f'{KEY}_b.metallib': b'MTLB', shader_lib.STAMP: STAMP.encode(), '_b_build.json': b'[]'})   # KEY's source is the library's only one
        self.build = t / 'build' / LIB; self.build.mkdir(parents=True)
        for n, b in files.items(): (self.build / n).write_bytes(b)
        self.whole, self.app = t / 'whole' / f'{LIB}.img', t / 'app' / f'{LIB}.img'   # the same files as an image; and as an app carries them: no sources
        (t / 'whole').mkdir(); (t / 'app').mkdir()
        shader_lib.write(files, str(self.whole)); shader_lib.write({n: b for n, b in files.items() if shader_lib.is_app_file(n)}, str(self.app))   # dst: a str
        self.libs = [self.build, self.whole]   # a build's folder and its image read alike
        env = mock.patch.dict(os.environ, {'DM_GAMES_DIR': str(self.games)}); env.start(); self.addCleanup(env.stop)   # restored afterwards
        self.g = game.load(ID)

    def argv(self, args):
        return mock.patch.object(sys, 'argv', ['shader_info.py', *map(str, args)])

    def report(self, lib, *args, **over):
        return report(lib, *args, sources=lib != self.app, **over)   # an app's image carries no source

    def cli(self, *args):
        """main() in-process on these arguments: (exit code, stdout)"""
        out = io.StringIO()
        with self.argv(args), contextlib.redirect_stdout(out): rc = si.main()
        return rc, out.getvalue()

    def red(self, *args):
        """main() on arguments it refuses: (what it printed first, the [RED] line: the message SystemExit carries)"""
        out = io.StringIO()
        with self.argv(args), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e: si.main()
        return out.getvalue(), str(e.exception)

    def test_describe(self):
        """The report of a compute shader: the bindings' kinds and registers, the image atomics with the atomic image's register, the library's stamp"""
        for lib in (*self.libs, self.app):   # the report needs no source: an app's image gives it too
            L = si.describe(self.g, KEY, lib)
            for want in ('  textures 1, images 2, image atomics yes (reg 0)',   # the register of the one image with atomics
                         '     3: tex  reg 0  texture2d<float>',
                         '     5: img  reg 0  texture2d<float, access::read_write>  (atomics)',
                         '     6: img  reg 1  texture2d<float, access::write>',
                         '     8: border  constant dm_border_t*',
                         f'  library {lib} (chain {CHAIN}; stamp game {ID} inputs 6e4b22d6c34c)'):
                self.assertIn(want, L, lib)
            self.assertEqual(L, self.report(lib), lib)
            self.assertEqual(self.cli(ID, KEY, '--lib', lib), (0, '\n'.join(self.report(lib)) + '\n'), lib)

    def test_files(self):
        """The last line lists what the library holds of the shader: an app's image keeps no source; a reflection the build gave no library stands alone"""
        for lib in (*self.libs, self.app):
            self.assertEqual(si.describe(self.g, KEY, lib)[-1], self.report(lib)[-1], lib)
            self.assertEqual(si.describe(self.g, KEY_NOC1, lib)[-1], f'  files {KEY_NOC1}_b.json in the library; no {KEY_NOC1}_b.metallib, {KEY_NOC1}_b.metal', lib)

    def test_control_size(self):
        """The control size is the reflection's c1 in bytes; `-` where the shader has none"""
        for lib in self.libs:
            self.assertEqual(si.describe(self.g, KEY, lib)[1], '  map cs_base.bin[12]; control 512 bytes', lib)
            self.assertEqual(si.describe(self.g, KEY_NOC1, lib)[:3], [f'key {KEY_NOC1}  stage pixel (ps)  /Lib/ps.bin#PS@0x10', '  map ps_base.bin[2]; control - bytes', '  entry main0'], lib)   # no thread group outside compute
            self.assertEqual(si.describe(self.g, KEY_EMPTYP, lib)[1], '  map cs_base.bin[3]; control - bytes', lib)

    def test_driver_reads(self):
        """The driver-reads line counts each bank's offsets and marks a computed index: the reflection's per-bank dict has two keys whatever it holds"""
        for lib in (*self.libs, self.app):
            self.assertEqual([l for l in si.describe(self.g, KEY_DRV, lib) if l.startswith('  driver')], ['  driver reads: 0 3 offset(s), 2 1 offset(s), dynamic'], lib)
            rc, out = self.cli(ID, KEY_DRV, '--lib', lib)
            self.assertEqual((rc, [l for l in out.splitlines() if l.startswith('  driver')]), (0, ['  driver reads: 0 3 offset(s), 2 1 offset(s), dynamic']), lib)

    def test_refused(self):
        """A key outside the map, a library without its reflection, a key that is not one, a library that is not there: one [RED] line each, after nothing"""
        for lib in (*self.libs, self.app):
            self.assertEqual(self.red(ID, KEY_ABSENT, '--lib', lib),
                             ('', f'[RED] {KEY_ABSENT}: {lib} holds no {KEY_ABSENT}_b.json: the library was not built with this shader (chain {si.chain_version()})'), lib)
        self.assertEqual(self.red(ID, '0123456789abcdef', '--lib', self.build), ('', f"[RED] 0123456789abcdef: not in {ID}'s shader_map.tsv (no source, so no state to report)"))
        for bad in ('abc', '0x' + KEY[:15], KEY + '0', KEY[:-1] + 'g', KEY[:-1] + 'G'):
            self.assertEqual(self.red(ID, bad, '--lib', self.build), ('', f'[RED] {bad!r} is not a 16-digit shader key'), bad)
        gone = self.build.with_name('b-000000000000')
        self.assertEqual(self.red(ID, KEY, '--lib', gone), ('', f'[RED] no shader library at {gone} (a folder or its .img); build it with dmsh_build.py or pass --lib'))
        self.assertEqual(self.cli(ID, '0x' + KEY.upper(), '--lib', self.build), (0, '\n'.join(self.report(self.build)) + '\n'))   # the key check takes capitals and a 0x prefix

    def test_map(self):
        """--map reads that shader map instead of the profile's own: the one a packed Mac app carries (Resources/dm/shader_map.tsv), also beside a profile without one, as in a clean checkout"""
        for lib in (*self.libs, self.app):
            self.assertEqual(self.cli(ID, KEY, '--lib', lib, '--map', self.other_map), (0, '\n'.join(self.report(lib, 'cs_addon.bin', 3, OTHER_SRC)) + '\n'), lib)
            self.assertEqual(self.cli(ID, KEY, '--lib', lib), (0, '\n'.join(self.report(lib)) + '\n'), lib)   # without it, the profile's own map
        (self.g.dir / 'shader_map.tsv').unlink()   # the profile of a clean checkout: no map of its own
        self.assertEqual(self.red(ID, KEY, '--lib', self.build), ('', f'[RED] {self.g.dir / "shader_map.tsv"} is missing: a profile without a shader map cannot name its shaders'))
        self.assertEqual(self.cli(ID, KEY, '--lib', self.app, '--map', self.other_map), (0, '\n'.join(self.report(self.app, 'cs_addon.bin', 3, OTHER_SRC)) + '\n'))
        self.assertEqual(self.red(ID, '0123456789abcdef', '--lib', self.build, '--map', self.other_map), ('', f'[RED] 0123456789abcdef: not in {self.other_map} (no source, so no state to report)'))   # it names the map read
        self.assertEqual(self.red(ID, KEY, '--lib', self.build, '--map', self.other_map.with_name('none.tsv')), ('', f'[RED] {self.other_map.with_name("none.tsv")} is missing: the shader map --map names'))

    def test_profile_by_path(self):
        """The game argument may be a profile folder's path (game.py find_dir), which needs no DM_GAMES_DIR"""
        with mock.patch.dict(os.environ, {'DM_GAMES_DIR': ''}):
            self.assertTrue(self.red(ID, KEY, '--lib', self.build)[1].startswith(f'[RED] no game profile {REPO / "dm/games" / ID / "game.tsv"}'))
            self.assertEqual(self.cli(self.g.dir, KEY, '--lib', self.build), (0, '\n'.join(self.report(self.build)) + '\n'))

    def test_msl(self):
        """--msl N, --grep and --ops read the source from a build's folder and from an image alike, a byte that is not UTF-8 replaced"""
        head = lambda lib: '\n'.join(self.report(lib)) + '\n'
        for lib in self.libs:
            rc, out = self.cli(ID, KEY, '--lib', lib, '--msl', '3')
            self.assertEqual((rc, out), (0, head(lib) + f'  MSL, first 3 of {len(LINES)} lines:\n' + numbered(LINES[:3])), lib)
            self.assertIn('\ufffd', out)   # the byte that is not UTF-8 replaced (errors='replace'), from a folder and from an image alike
            self.assertEqual(self.cli(ID, KEY, '--lib', lib, '--msl'), (0, head(lib) + f'  MSL, first {len(LINES)} of {len(LINES)} lines:\n' + numbered(LINES)), lib)   # N is 40 without a value
            self.assertEqual(self.cli(ID, KEY, '--lib', lib, '--grep', 'img1'), (0, head(lib) + "  MSL: 2 line(s) with 'img1'\n" + f'    4: {LINES[3]}\n    7: {LINES[6]}\n'), lib)
            rc, out = self.cli(ID, KEY, '--lib', lib, '--ops')
            self.assertEqual((rc, out[:len(head(lib))]), (0, head(lib)), lib)
            ops = out[len(head(lib)):].splitlines()   # the write walked back to its one texture read
            self.assertEqual(ops[0], '  colour path: 1 image write(s); sqrt/rsqrt in the MSL 0, on a write path 0', lib)
            self.assertTrue(ops[1].startswith('    line 7: img1.write <- tex0.read(); ops none; colour constants none; direct (the sample is the value); '), lib)
            self.assertTrue(out.endswith('  summary: 1 direct (the sample is the value)\n'), lib)

    def test_no_sources(self):
        """An app's image keeps .metallib, .json and .tsv only: --msl, --grep and --ops print the report, then one [RED] line saying where the sources are. A library with other shaders'
        sources but none of this key's says that instead"""
        for opt in (('--msl', '5'), ('--grep', 'img1'), ('--ops',)):
            self.assertEqual(self.red(ID, KEY, '--lib', self.app, *opt), ('\n'.join(self.report(self.app)) + '\n', no_sources(KEY)), opt)
        for lib in (*self.libs, self.app):   # a pixel shader the build wrote no source for
            why = no_sources(KEY_NOC1) if lib == self.app else f'[RED] {KEY_NOC1}: the library carries MSL sources, but no {KEY_NOC1}_b.metal'
            for opt in (('--msl',), ('--grep', 'kernel'), ('--ops',)):
                self.assertEqual(self.red(ID, KEY_NOC1, '--lib', lib, *opt)[1], why, (lib, opt))

    def test_script(self):
        """As a terminal runs it: the report on stdout; the [RED] line on stderr with exit status 1; --help says control size, names --map and the app's two places, and no --package;
        the docstring's usage line names every option"""
        script, env = str(REPO / 'dm/tools/shader_info.py'), {**os.environ, 'DM_GAMES_DIR': str(self.games)}
        r = subprocess.run([sys.executable, script, ID, KEY, '--lib', str(self.whole), '--msl', '3'], env=env, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stderr), (0, ''), r.stderr)
        self.assertEqual(r.stdout, '\n'.join(self.report(self.whole)) + '\n' + f'  MSL, first 3 of {len(LINES)} lines:\n' + numbered(LINES[:3]))
        r = subprocess.run([sys.executable, script, ID, KEY, '--lib', str(self.app), '--msl', '5'], env=env, capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (1, '\n'.join(self.report(self.app)) + '\n', no_sources(KEY) + '\n'))
        r = subprocess.run([sys.executable, script, '--help'], env={**env, 'COLUMNS': '200'}, capture_output=True, text=True)   # unwrapped: what the help says
        self.assertEqual((r.returncode, r.stderr), (0, ''), r.stderr)
        for want in ('[--map PATH]', 'Contents/Resources/dm/shader_map.tsv', 'Contents/PlugIns/ShaderLibraries.bundle', 'Contents/Resources/msl/b-<chain>.img'): self.assertIn(want, r.stdout)
        self.assertNotIn('--package', r.stdout)
        self.assertIn('Report one built shader: stage, control size, bindings, atomics, driver reads, MSL', r.stdout)
        usage = [l for l in str(si.__doc__).splitlines() if l.strip().startswith('python3 dm/tools/shader_info.py')]   # the docstring's usage line names every option
        self.assertEqual(len(usage), 1)
        for opt in ('--lib', '--map', '--msl', '--grep', '--ops'): self.assertIn(opt, usage[0], opt)


if __name__ == '__main__':
    unittest.main()
