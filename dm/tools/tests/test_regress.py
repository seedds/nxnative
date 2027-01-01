#!/usr/bin/env python3
# scripts/regress.py: the parts that need no game, GPU or git revision: the MSL interface reader (GitHub issue #283), the [RED] normalization, the routes, and the comparisons
import concurrent.futures as cf, fcntl, importlib.util, json, os, shutil, subprocess, sys, tempfile, textwrap, threading, time, unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('regress', REPO / 'scripts/regress.py')
assert spec is not None and spec.loader is not None
regress = importlib.util.module_from_spec(spec); spec.loader.exec_module(regress)

VS = '''struct main0_out
{
    float4 m_51 [[user(locn0)]];
    float4 m_55 [[user(locn2), flat]];
    float4 gl_Position [[position, invariant]];
};

struct main0_in
{
    float4 a0 [[attribute(0)]];
};

vertex main0_out main0(main0_in in [[stage_in]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])
{
}

vertex main0_out main0_z(main0_in in [[stage_in]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]])
{
}
'''
PS = '''struct main0_out
{
    float4 c0 [[color(0)]];
};

struct main0_in
{
    float4 m_1 [[user(locn0)]];
    float4 m_2 [[user(locn1)]];
    int4 m_3 [[user(locn2), flat]];
};

fragment main0_out main0(main0_in in [[stage_in]], constant spvDescriptorSetBuffer0& spvDescriptorSet0 [[buffer(0)]], float4 gl_FragCoord [[position]])
{
}
'''


class Regress(unittest.TestCase):
    def test_gl_chain_key_tracks_the_glsl_compiler(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); compiler = root / 'glslangValidator'; compiler.write_bytes(b'compiler version one')
            tree = NS(path=root)
            g = NS(kind='gl', ver='v0', shader_roots=list)
            with patch.dict(os.environ, {}, clear=True), patch.object(regress, 'gl_sources_digest', return_value='0' * 64), \
                 patch.object(regress.shutil, 'which', return_value=str(compiler)):
                before = regress.chain_key(tree, g, 'other tools')
                self.assertEqual(before, regress.chain_key(tree, g, 'other tools'))
                compiler.write_bytes(b'compiler version two')
                self.assertNotEqual(before, regress.chain_key(tree, g, 'other tools'))

    def test_toolchain_fingerprint_survives_a_remount(self):   # the Metal toolchain's mount point gets a new random name at each boot; chain keys must not follow it
        mnt = '/private/var/run/com.apple.security.cryptexd/mnt/com.apple.MobileAsset.MetalToolchain-v27.2.47.0.'
        def toolchain(suffix, version='32023.922'):
            out = {'spirv-cross': 'Git commit:  Timestamp: 2026-09-16T11:27:19\n',
                   'metal': f'Apple metal version {version} (metalfe-{version}.4)\nTarget: air64-apple-darwin27.0.0\nThread model: posix\n'
                            f'InstalledDir: {mnt}{suffix}/Metal.xctoolchain/usr/metal/current/bin\n',
                   '--show-sdk-build-version': '26B118\n'}
            return lambda cmd, **kw: NS(stdout=next(v for k, v in out.items() if k in cmd), stderr='')
        with patch.object(regress, 'sh', toolchain('em8TI5')): first = regress.toolchain_fp()
        with patch.object(regress, 'sh', toolchain('Xq3ZpA')): self.assertEqual(first, regress.toolchain_fp())
        with patch.object(regress, 'sh', toolchain('em8TI5', '32023.950')): self.assertNotEqual(first, regress.toolchain_fp())
        g = NS(kind='gl', ver='v0', shader_roots=list)
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {}, clear=True), patch.object(regress, 'gl_sources_digest', return_value='0' * 64), \
             patch.object(regress.shutil, 'which', return_value=None):
            keys = []
            for suffix in ('em8TI5', 'Xq3ZpA'):
                with patch.object(regress, 'sh', toolchain(suffix)): keys.append(regress.chain_key(NS(path=Path(d)), g, regress.toolchain_fp()))
            self.assertEqual(keys[0], keys[1])

    def test_gl_manifest_preserves_translation_failures(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'translations.json'
            p.write_text(json.dumps({'a_frag': {'st': 'ok', 'msl': 'abc', 'refl': 'def'}, 'b_frag': {'st': 'translation failed', 'err': 'sampler limit'}}))
            built = regress.gl_manifest(p, True, Path(d) / 'log')
            self.assertEqual((built['a_frag']['st'], built['b_frag']['st']), ('ok', 'translation failed'))
            failed = regress.gl_manifest(p, False, Path(d) / 'log')
            self.assertEqual((failed['a_frag']['st'], failed['b_frag']['st']), ('library failed', 'translation failed'))
            p.write_text('{}')
            with self.assertRaises(regress.HarnessError): regress.gl_manifest(p, True, Path(d) / 'log')

    def test_gl_game_capture_roots_and_provisional_route(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); build = root / '0100000000000000_build'
            (build / 'patched_v0').mkdir(parents=True); (build / 'shader/gl').mkdir(parents=True)
            capture = build / 'extract/v0/gl_capture'; capture.mkdir(parents=True)
            profile = build / 'profile/0100000000000000'; profile.mkdir(parents=True)
            (profile / 'game.tsv').write_text('name\tSynthetic GL game\n')
            (profile / 'smoke.tsv').write_text('secs\t120\nsave\tnew\n')
            g = regress.Game(root, build)
            self.assertEqual(g.kind, 'gl'); self.assertEqual(g.route()['secs'], 120)
            with patch.object(regress.Game, 'romfs', return_value=root / 'romfs'):
                self.assertEqual(g.shader_roots(), [root / 'romfs', capture, build / 'extract/v0/ExeFS/main'])

    def test_run_env_cloud_saves_off(self):   # an inherited DM_SAVE_SYNC would sync a route's scratch save with the player's cloud save (docs/reference/services.md)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            g = NS(id='0100000000000000', folder=root, build=root / 'build', kind='nvn', romfs=lambda: root / 'romfs')
            art = {'lib': root / 'lib', 'profile': root / 'profile'}
            route = {'save': 'new'}
            with patch.dict(os.environ, DM_SAVE_SYNC=str(root / 'cloud'), DM_SAVE_SYNC_CHOICE='cloud'):
                env, src = regress.run_env(g, art, route, root / 'run', NS(env=[], no_hud=True))
                self.assertEqual((env['DM_SAVE_SYNC'], env['DM_SAVE'], src), ('0', str(root / 'run/save'), None))
                self.assertNotIn('DM_SAVE_SYNC_CHOICE', env)   # the player's answer to which save to keep
                self.assertNotIn('DM_SAVE_SYNC_CHOICE', regress.run_env(g, art, route, root / 'run', NS(env=['DM_SAVE_SYNC_CHOICE=cloud'], no_hud=True))[0])
                with self.assertRaises(regress.HarnessError): regress.run_env(g, art, route, root / 'run', NS(env=[f'DM_SAVE_SYNC={root}/cloud'], no_hud=True))
                self.assertEqual(regress.run_env(g, art, route, root / 'run', NS(env=['DM_SAVE_SYNC=0'], no_hud=True))[0]['DM_SAVE_SYNC'], '0')

    def test_impact_without_machine_paths(self):
        env = {k: v for k, v in regress.os.environ.items() if k not in ('REGRESS_ROOT', 'REGRESS_GAMES')}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            command = [regress.sys.executable, REPO / 'scripts/regress.py']
            result = regress.sh([*command, 'impact', 'HEAD..HEAD'], cwd=root, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('## regress.py impact', result.stdout)
            self.assertEqual(list(root.iterdir()), [])   # an unset root must not become cwd/reports
            out = root / 'explicit'
            result = regress.sh([*command, 'impact', 'HEAD..HEAD', '--out', out], cwd=root, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads((out / 'impact.json').read_text())['schema'], 'nxnative-impact/1')
            self.assertTrue((out / 'impact.md').is_file())
            harness = root / 'harness'; harness.mkdir()
            result = regress.sh([*command, '--root', harness, 'impact', 'HEAD..HEAD'], cwd=root, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(len(list((harness / 'reports').glob('*/impact.json'))), 1)

    def test_game_commands_require_machine_paths(self):
        env = dict(regress.os.environ, REGRESS_ROOT='', REGRESS_GAMES='')
        with tempfile.TemporaryDirectory() as td:
            command = [regress.sys.executable, REPO / 'scripts/regress.py']
            for cmd in ('baseline', 'check', 'chain', 'usage', 'list'):
                with self.subTest(cmd=cmd):
                    result = regress.sh([*command, cmd], cwd=td, env=env)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn('set --root (REGRESS_ROOT) and --games-dir (REGRESS_GAMES)', result.stderr)
            for option, missing in (('--root', '--games-dir (REGRESS_GAMES)'), ('--games-dir', '--root (REGRESS_ROOT)')):
                with self.subTest(option=option):
                    result = regress.sh([*command, option, td, 'check'], cwd=td, env=env)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn('set ' + missing + ':', result.stderr)
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_game_commands_stop_without_games(self):
        env = dict(regress.os.environ, REGRESS_ROOT='', REGRESS_GAMES='', REGRESS_SKIP='')
        with tempfile.TemporaryDirectory() as td:
            root, empty = Path(td) / 'harness', Path(td) / 'empty'; empty.mkdir()
            (empty / 'no-build').mkdir()   # an NSP folder without a Mac build
            populated = Path(td) / 'populated'
            build = populated / 'Example [0100000000000001]' / '0100000000000001_build'
            (build / 'tools').mkdir(parents=True); (build / 'tools/dmhost').write_bytes(b'host')
            (build / 'patched_v0').mkdir(); (build / 'shader/pkg').mkdir(parents=True)
            command = [regress.sys.executable, REPO / 'scripts/regress.py', '--root', root]
            game_cmds = ('baseline', 'check', 'chain', 'capture', 'replay', 'usage')
            for games, cmds in ((Path(td) / 'mistyped', ('list', 'check')), (empty, ('list', *game_cmds))):
                for cmd in cmds:
                    with self.subTest(games=games.name, cmd=cmd):
                        result = regress.sh([*command, '--games-dir', games, cmd], cwd=td, env=env)
                        self.assertEqual(result.returncode, 2)
                        self.assertEqual(result.stderr, f'[RED] regress.py: no game with a Mac build under {games}\n')
                        self.assertEqual(result.stdout, '')
            for cmd in game_cmds:
                with self.subTest(games='missing-id', cmd=cmd):
                    result = regress.sh([*command, '--games-dir', populated, cmd, '--games', '0100000000000002'], cwd=td, env=env)
                    self.assertEqual(result.returncode, 2)
                    self.assertEqual(result.stderr, f'[RED] regress.py: no Mac build of 0100000000000002 under {populated} (found: 0100000000000001)\n')
                    self.assertEqual(result.stdout, '')
            self.assertFalse(root.exists())

    def test_interface(self):
        vo, fi = regress.msl_io(VS, 'main0_z', 'vs'), regress.msl_io(PS, 'main0', 'ps')
        self.assertEqual(vo, {'locn0': 'float4', 'locn2': 'float4'})
        self.assertEqual(fi, {'locn0': 'float4', 'locn1': 'float4', 'locn2': 'int4'})
        self.assertIsNone(regress.msl_io(VS, 'main1', 'vs'))
        self.assertEqual(regress.msl_io('fragment main0_out main0(constant X& x [[buffer(0)]])\n{\n}\n', 'main0', 'ps'), {})   # no stage inputs

    def test_red_normalized(self):
        a = regress.normalize_red('[dm] [RED] shader 0a91af5bef8578e2: 12 bindings at 0x1f00 in /Volumes/NX/games/x [y]/b')
        b = regress.normalize_red('[dm] [RED] shader 1b91af5bef8578e3: 7 bindings at 0x2000 in /tmp/z')
        self.assertEqual(a, b)
        # Scarlet: one red line, its register zero in one run ("x1=0") and not in the other ("x1=0x1")
        a = regress.normalize_red('[dm] [RED] NVN unimplemented function called: nvnCommandBufferSetConservativeRasterDilate (x0=0x7f3c2a10 x1=0 x2=0x3)')
        b = regress.normalize_red('[dm] [RED] NVN unimplemented function called: nvnCommandBufferSetConservativeRasterDilate (x0=0x7f3c2a10 x1=0x1 x2=0x3)')
        self.assertEqual(a, b)
        self.assertEqual(regress.red_kinds(a.replace('x#=#', 'x#=0x#')), [a])   # a kind stored in an older baseline

    def test_red_missing_libraries(self):   # Tears of the Kingdom, 2026-10-28: ~2,000 shaders per run the chain build does not hold, other names each run
        M = regress.MISSING_LIB
        lib = '/Volumes/T7/nsp/The Legend of Zelda Tears of the Kingdom/0100F2C0115B6000-work/regress/chain/nvn-a78f966a7b38-922b2b7671c9-7fb6953e58a81bc8/b-a78f966a7b38'
        fused = (f'[dm] [nvn-mtl] [RED] failed to load shader c41c950044f80287_b: cannot open {lib}/c41c950044f80287_b.metallib'
                 f'[dm] [nvn-mtl] [RED] failed to load shader 3470b30952386168_b: cannot open {lib}/3470b30952386168_b.metallib')
        self.assertEqual([regress.normalize_red(m) for m in regress.red_messages(fused)], [M, M])   # two threads' messages on one line (LOG before the stream lock)
        self.assertEqual(regress.normalize_red('[dm] [nvn-mtl] [RED] failed to load shader 7ae4bdc2749fd127_b: no reflection json'), M)
        self.assertEqual(regress.normalize_red('[dm] [nvn-mtl] [RED] shader 607bd409ec4ee6e4 (pixel) failed to load: build the shaders with dm/gfx/tools/dmsh_build.py first'), M)
        # a library Metal could not load is not a missing one; a key with a suffix is still a key
        self.assertEqual(regress.normalize_red('[dm] [nvn-mtl] [RED] failed to load shader 7ae4bdc2749fd127_b: Function main0 has a deserialization error'),
                         'failed to load shader <key>_b: Function main# has a deserialization error')
        self.assertEqual(regress.normalize_red(f'[dm] [nvn-mtl] [RED] pulling library of 1cbf4bb2a0d39e17_b not usable (no library: cannot open {lib}/x)'),
                         regress.normalize_red(f'[dm] [nvn-mtl] [RED] pulling library of 9e0d17c3b4a5f601_b not usable (no library: cannot open {lib}/y)'))
        text = '\n'.join([fused, '[dm] [nvn-mtl] [RED] failed to load shader 7ae4bdc2749fd127_b: no reflection json', '[dm] frame 3'])
        self.assertEqual(regress.read_log(text)[0], {M: 3})
        # kinds stored by the harness before (keys cut into "#" fragments, fused messages, cut at 200 characters) read as the one kind
        old = {'failed to load shader #c#f#dce#a_b: cannot open <path> [nvn-mtl] [RED] failed to load shader f#a#cdfe#a#eb_b: cannot open <path>': 1,
               'failed to load shader #d#c#cd#ad_b: cannot open <path> Legend of Zelda Tears of the Kingdom<path> [nvn-mtl] [RED] failed to load shader #e#a#ba#_b: no reflection json': 1,
               'failed to load shader #e#d#e#fbd#_b: cannot open <path> Legend of Zelda Tears of the Kingdom<path> [nvn-mtl] [RED] failed to load shader #e#d#e#fbd#_b: cannot open <path> Legend of Zelda Tears of the ': 1,
               'shader #bd#f#e#c (pixel) failed to load: build the shaders with dm<path> first': 7, 'NVN unimplemented function called: x (x#=#)': 2,
               'pulling library of #f#c#dbf_b not usable (no library: cannot open <path> Legend of Zel': 1, 'compile of #a#e_b failed: x': 1}
        for tail in ('failed to load shader f#d#d#e#a#c#_b: no refle', 'failed to', 'fail'):   # the cut-off last message of a 200-character kind
            head, sep = 'failed to load shader #a#e_b: cannot open <path> Legend of Zelda Tears of the Kingdom<path>', ' [nvn-mtl] [RED] '
            old[head + ' ' * (200 - len(head) - len(sep) - len(tail)) + sep + tail] = 1
        self.assertEqual(regress.red_counts({'red': old}), {M: 20, 'NVN unimplemented function called: x (x#=#)': 2, 'compile of <key>_b failed: x': 1})
        route = {'reach': None}
        base = [{'exit': None, 'max_frame': 500, 'red': old}, {'exit': None, 'max_frame': 500, 'red': {M: 2303}}]
        lv, known, d = regress.smoke_diff(base, [{'exit': None, 'max_frame': 500, 'red': {M: 1641, 'NVN unimplemented function called: x (x#=#)': 1, 'compile of <key>_b failed: x': 1}}], route)
        self.assertFalse(lv['REGRESSION'] or lv['CHANGED'], lv)
        lv, known, d = regress.smoke_diff(base, [{'exit': None, 'max_frame': 500, 'red': {M: 9000}}], route)   # only a jump far beyond the run-to-run spread is news
        self.assertTrue(any('missing shader libraries' in x for x in lv['CHANGED']), lv)
        lv, known, d = regress.smoke_diff([{'exit': None, 'max_frame': 500, 'red': {}}], [{'exit': None, 'max_frame': 500, 'red': {M: 3}}], route)
        self.assertEqual(d['new_red'], [{'text': M, 'count': 3}])   # a game whose baseline holds every shader it asks for

    def test_hang_evidence(self):   # a hung host is asked for its state dump and sampled before the watchdog stops it
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td); (cwd / 'ctl').write_text('shot x.png\n')
            def fake(cmd, **kw):
                self.assertEqual(cmd[:2], ['sample', '4242']); Path(cmd[cmd.index('-file') + 1]).write_text('Call graph:\n'); return NS(returncode=0)
            with patch.object(regress.time, 'sleep'), patch.object(regress.subprocess, 'run', fake):
                self.assertEqual(regress.hang_evidence(NS(pid=4242), cwd), 'hang_sample.txt')
            self.assertEqual((cwd / 'ctl').read_text(), 'shot x.png\ndump\n')
            with patch.object(regress.time, 'sleep'), patch.object(regress.subprocess, 'run', side_effect=OSError):
                self.assertIsNone(regress.hang_evidence(NS(pid=4242), cwd))

    def test_gl_frames_progress_while_display_link_messages_stop(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            now = [0.0]; log = Path(td) / 'log.txt'
            child = NS(pid=4242, returncode=0, poll=lambda: 0 if now[0] >= 1.5 else None, send_signal=lambda _: None, wait=lambda _: None)
            cafe = NS(poll=lambda: 0)
            def popen(cmd, **kw):
                if cmd[0] == 'caffeinate': return cafe
                kw['stdout'].write('[dm] [nvn-mtl] presents 1\n'); kw['stdout'].flush(); return child
            def sleep(secs):
                now[0] += secs
                with log.open('a') as f: f.write(f'[dm] [gl] frame {int(now[0] * 1200)}: draws 10\n')
            for name, value in (('check_disk', None), ('wait_idle', True), ('take_lock', None), ('footprint', None), ('hang_evidence', None)):
                stack.enter_context(patch.object(regress, name, return_value=value))
            stack.enter_context(patch.object(regress.subprocess, 'Popen', side_effect=popen))
            stack.enter_context(patch.object(regress.time, 'monotonic', side_effect=lambda: now[0]))
            stack.enter_context(patch.object(regress.time, 'sleep', side_effect=sleep))
            r = regress.run_watched(['host'], {}, Path(td), log, NS(min_free_gb=0, wait_idle=0, lock=None), limit=2, hang=0.5, kind='gl', what='synthetic')
            self.assertIsNone(r['hang_at_s'])
            self.assertGreaterEqual(r['max_frame'], 1200)

    def _run_synthetic_watched(self, first_at, limit, start_limit=None, shots=(1,), kind='nvn', hang=30, say=None):
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            now = [0.0]; log = Path(td) / 'log.txt'; ctl = Path(td) / 'ctl'; frames = Path(td) / 'frames.tsv'
            stopped = [False]
            def stop(_): stopped[0] = True
            child = NS(pid=4242, returncode=0, poll=lambda: 0 if stopped[0] else None, send_signal=stop, wait=lambda _: None)
            cafe = NS(poll=lambda: 0)
            first_shot = []

            def popen(cmd, **kw):
                return cafe if cmd[0] == 'caffeinate' else child

            def sleep(secs):
                now[0] += secs
                if kind == 'prebuild':
                    with log.open('a') as f: f.write(f'tick {now[0]}\n')
                elif first_at is not None and now[0] >= first_at:
                    if not frames.exists(): frames.write_text(f'frame\tname\tvalue\n100\t@t_s\t{now[0]}\n')
                    else:
                        with frames.open('a') as f: f.write(f'{100 + int((now[0] - first_at) * 60)}\t@t_s\t{now[0]}\n')
                if not first_shot and ctl.exists() and 'shot ' in ctl.read_text(): first_shot.append(now[0])
            for name, value in (('check_disk', None), ('wait_idle', True), ('take_lock', None), ('footprint', None), ('hang_evidence', None)):
                stack.enter_context(patch.object(regress, name, return_value=value))
            stack.enter_context(patch.object(regress, 'say', say if say is not None else (lambda *_: None)))
            stack.enter_context(patch.object(regress.subprocess, 'Popen', side_effect=popen))
            stack.enter_context(patch.object(regress.time, 'monotonic', side_effect=lambda: now[0]))
            stack.enter_context(patch.object(regress.time, 'sleep', side_effect=sleep))
            r = regress.run_watched(['host'], {}, Path(td), log, NS(min_free_gb=0, wait_idle=0, lock=None), limit=limit, hang=hang,
                                    kind=kind, what='synthetic', shots=list(shots), frames=frames if kind == 'nvn' else None, start_limit=start_limit)
            return r, first_shot, ctl.read_text()

    def test_shots_count_from_the_first_frame(self):   # GitHub issue #3513: a cold start prepares pipelines for minutes before frame 1
        r, first_shot, ctl_text = self._run_synthetic_watched(first_at=10.0, limit=12, start_limit=30, shots=(1,))
        self.assertEqual(len(first_shot), 1, 'the shot was never requested')
        self.assertGreaterEqual(first_shot[0], 11.0, 'a shot timed from the process start, not from the first frame')
        self.assertIn('shot_1s.png', ctl_text)
        self.assertGreaterEqual(r['wall'], 22.0, 'the run stopped early, charging the cold start to the play time')
        self.assertEqual(r['frame_at'](0), 100, 'a reach deadline charged for the time before the first frame')

    def test_cold_startup_exceeding_limit_waits_for_first_frame(self):   # GitHub issue #3513: startup longer than the play route (e.g. 933 s cold prepare vs 400 s route)
        r, first_shot, ctl_text = self._run_synthetic_watched(first_at=25.0, limit=12, start_limit=30, shots=(1,))
        self.assertEqual(r['first_frame_s'], 25.0)
        self.assertEqual(len(first_shot), 1, 'exited before frame 1 when startup exceeded limit')
        self.assertGreaterEqual(first_shot[0], 26.0)
        self.assertIn('shot_1s.png', ctl_text)
        self.assertGreaterEqual(r['wall'], 37.0)
        self.assertEqual(r['frame_at'](0), 100)

    def test_wedged_boot_without_first_frame_stops_at_start_limit(self):   # a broken boot that never presents a frame still times out cleanly
        r, first_shot, ctl_text = self._run_synthetic_watched(first_at=None, limit=12, start_limit=30, shots=(1,))
        self.assertIsNone(r['first_frame_s'])
        self.assertEqual(r['max_frame'], -1)
        self.assertEqual(r['frame_at'](10), -1)
        self.assertIsNone(r['exit'])
        self.assertEqual(r['wall'], 30.0)
        self.assertEqual(first_shot, [])
        self.assertEqual(ctl_text, '')

    def test_prebuild_uses_wall_limit(self):   # prebuild never sets first_frame_s and stays bounded by its own wall limit
        r, _, _ = self._run_synthetic_watched(first_at=None, limit=5, start_limit=30, shots=(), kind='prebuild')
        self.assertIsNone(r['first_frame_s'])
        self.assertEqual(r['wall'], 5.0)

    def test_smoke_run_shifts_window_and_bounds_nvn_startup(self):
        route = dict(secs=10, quick=10, prebuild='off', keys='', reach=None, window=(4.0, 4.0), shots=[], hang=20)
        art = dict(host='host', modules='modules', host_key='h', modules_key='m')
        a = NS(prebuild_limit=1200)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td); seen = {}
            def watched_nvn(cmd, env, cwd, log, *args, **kw):
                seen['nvn'] = kw.get('start_limit')
                log.write_text('')
                rows = ['frame\tname\tvalue']
                for i in range(1, 540):
                    t = 25.0 + i / 60.0
                    rows += [f'{i}\t@t_s\t{t:.3f}', f'{i}\t@frame_ms\t16.667', f'{i}\t@present_ms\t16.667']
                (cwd / 'frames.tsv').write_text('\n'.join(rows) + '\n')
                return dict(exit=None, hang_at_s=None, hang_sample=None, first_frame_s=25.0, max_frame=539, peak_mb=100, busy=False, presents=[], t0=0)
            with patch.object(regress, 'run_env', return_value=({}, None)), patch.object(regress, 'run_watched', watched_nvn):
                run = regress.smoke_run(NS(kind='nvn', id='game', get_depth_zero=False), None, art, route, True, out, a)
            self.assertEqual(seen['nvn'], 1200)
            self.assertEqual(run['window'], [29.0, 33.0])
            self.assertAlmostEqual(run['fps'], 60.0, delta=1.0)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td); seen = {}
            def watched_gl(cmd, env, cwd, log, *args, **kw):
                seen['gl'] = kw.get('start_limit')
                log.write_text('')
                return dict(exit=None, hang_at_s=None, hang_sample=None, first_frame_s=25.0, max_frame=400, peak_mb=100, busy=False,
                            presents=[(29.0, 100), (33.0, 340)], t0=0)
            with patch.object(regress, 'run_env', return_value=({}, None)), patch.object(regress, 'run_watched', watched_gl):
                run = regress.smoke_run(NS(kind='gl', id='game', get_depth_zero=False), None, art, route, True, out, a)
            self.assertEqual(seen['gl'], 10)
            self.assertEqual(run['fps'], 60.0)

    def test_routes(self):   # every profile's smoke.tsv reads
        for f in (REPO / 'dm/games').glob('*/smoke.tsv'):
            r = regress.read_route(f)
            self.assertTrue(r['secs'] > 0 and r['quick'] > 0, f)
            self.assertIsInstance(r['keys'], str, f)   # title-screen routes need no input
            if r['reach']: self.assertTrue(r['reach'][1] <= r['secs'], f)

    def test_route_keys_are_optional_and_preserved(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / 'smoke.tsv'
            for row, keys in (('', ''), ('keys\t\n', ''), ('keys\t1:A,2:B\n', '1:A,2:B')):
                with self.subTest(row=row):
                    f.write_text('save\tnew\nsecs\t40\nquick\t35\nreach\t1200@30\n' + row)
                    r = regress.read_route(f)
                    self.assertEqual(r['keys'], keys)
                    self.assertEqual(r['save'], 'new')
                    self.assertEqual(r['reach'], (1200, 30.0))

    def test_chain_diff(self):
        b = {'shaders': {'a': {'st': 'ok', 'msl': '1'}, 'b': {'st': 'ok', 'msl': '2'}, 'c': {'st': 'metal failed'}, 'd': {'st': 'ok', 'msl': '4'}},
             'interface': {'bad': [{'vs': 'v', 'entry': 'main0', 'ps': 'p', 'missing': ['locn1'], 'type': []}]}}
        c = {'shaders': {'a': {'st': 'ok', 'msl': '1'}, 'b': {'st': 'metal failed', 'err': 'x'}, 'c': {'st': 'ok', 'msl': '3'}, 'd': {'st': 'ok', 'msl': '5'}, 'e': {'st': 'translation failed', 'err': 'y'}},
             'interface': {'bad': [{'vs': 'v', 'entry': 'main0', 'ps': 'p', 'missing': ['locn1'], 'type': []}, {'vs': 'w', 'entry': 'main0', 'ps': 'p', 'missing': ['locn6'], 'type': []}]}}
        d = regress.chain_diff(b, c)
        self.assertEqual([x['key'] for x in d['newly_failing']], ['b']); self.assertEqual(d['newly_passing'], ['c'])
        self.assertEqual([x['key'] for x in d['added_failing']], ['e'])   # shader_regressions.py does not count a new key; the harness lists it apart
        self.assertEqual(d['changed']['msl'], 1); self.assertEqual(d['changed']['keys'], ['d'])
        self.assertEqual([x['vs'] for x in d['interface']['new']], ['w']); self.assertEqual(len(d['interface']['known']), 1)

    def test_nvn_manifest_reads_losses_from_the_reflection(self):   # a cache hit translates nothing, so only the reflection knows
        k = '0123456789abcdef'
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / '_b_build.json').write_text(json.dumps([{'key': k, 'st': 'ok'}, {'key': 'f' * 16, 'st': 'ok'}]))
            handle = 'translator: Failed to find handle source for bindless access of type "texture2D".'
            (d / f'{k}_b.json').write_text(json.dumps({'key': k + '_b', 'entries_lost': ['layer'], 'notes': [handle, handle, 'translator: Bindless handle taken from the one c[2] handle among its phi inputs.']}))
            (d / f'{"f" * 16}_b.json').write_text(json.dumps({'key': 'f' * 16 + '_b', 'notes': []}))
            m = regress.nvn_manifest(d, 1)
        self.assertEqual((m[k]['deleted'], m[k]['lost']), ({'texture2D': 2}, {'layer': 1}))
        self.assertNotIn('deleted', m['f' * 16]); self.assertNotIn('lost', m['f' * 16])

    def test_nvn_manifest_decodes_each_base_reflection_once_and_preserves_edge_cases(self):
        k_ok, k_bad, k_missing = '0123456789abcdef', '1111111111111111', '2222222222222222'
        handle = 'translator: Failed to find handle source for bindless access of type "texture2D".'
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / '_b_build.json').write_text(json.dumps([
                {'key': k_ok, 'st': 'ok'},
                {'key': k_bad, 'st': 'ok'},
                {'key': k_missing, 'st': 'ok'},
            ]))
            (d / f'{k_ok}_b.json').write_text(json.dumps({
                'key': k_ok + '_b', 'chain': 'c1', 'chain_metal': 'mac', 'chain_compiler': 'x1',
                'entries_lost': ['layer'], 'notes': [handle],
            }))
            (d / f'{k_ok}_bg0.json').write_text('{not valid json')   # variant raw-byte fallback
            (d / f'{k_bad}_b.json').write_text('{broken')
            real_loads = regress.json.loads
            decode_count = 0
            def counting_loads(*a, **kw):
                nonlocal decode_count
                decode_count += 1
                return real_loads(*a, **kw)
            with patch.object(regress.json, 'loads', side_effect=counting_loads):
                m = regress.nvn_manifest(d, 1)
            # 1 for _b_build.json + 1 for k_ok_b.json + 1 for k_ok_bg0.json + 1 for k_bad_b.json = 4 total (each base decoded once).
            self.assertEqual(decode_count, 4)
            self.assertEqual((m[k_ok]['deleted'], m[k_ok]['lost']), ({'texture2D': 1}, {'layer': 1}))
            self.assertEqual(m[k_ok]['refl'], regress.refl_hash(d / f'{k_ok}_b.json'))
            self.assertIn('var', m[k_ok])
            # Malformed base reflection keeps refl=None with no loss keys; absent base reflection omits refl entirely.
            self.assertIn('refl', m[k_bad]); self.assertIsNone(m[k_bad]['refl'])
            self.assertNotIn('deleted', m[k_bad]); self.assertNotIn('lost', m[k_bad])
            self.assertNotIn('refl', m[k_missing])
            self.assertNotIn('deleted', m[k_missing]); self.assertNotIn('lost', m[k_missing])
            # Malformed variant JSON still hashes raw bytes (changing bytes changes var).
            var_before = m[k_ok]['var']
            (d / f'{k_ok}_bg0.json').write_text('{still broken!')
            self.assertNotEqual(regress.nvn_manifest(d, 1)[k_ok]['var'], var_before)

    def loss(self, base, cand):
        return regress.chain_diff({'shaders': {k: {'st': 'ok', **e} for k, e in base.items()}}, {'shaders': {k: {'st': 'ok', **e} for k, e in cand.items()}})['losses']

    def test_new_deleted_read_is_caught(self):
        x = self.loss({'a': {}}, {'a': {'deleted': {'texture2D': 1}}})['deleted']
        self.assertEqual((x['baseline'], x['candidate'], x['rose'], x['held']), (0, 1, 1, 0))
        self.assertEqual(x['keys'], [{'key': 'a', 'baseline': {}, 'candidate': {'texture2D': 1}}])

    def test_new_lost_entry_is_caught(self):
        x = self.loss({'a': {'lost': {'integer output': 1}}}, {'a': {'lost': {'integer output': 1, 'layer': 1}}})['lost']
        self.assertEqual((x['rose'], x['held']), (1, 0))
        self.assertEqual(x['keys'][0]['candidate'], {'integer output': 1, 'layer': 1})

    def test_known_losses_do_not_fail(self):
        same = {'a': {'deleted': {'texture2D': 26}, 'lost': {'layer': 1}}}
        for kind, x in self.loss(same, same).items():
            self.assertEqual((x['rose'], x['held'], x['keys']), (0, 1, []), kind)

    def test_a_fix_elsewhere_does_not_hide_a_new_loss(self):   # the totals fall from 5 to 2, and b still lost one more
        x = self.loss({'a': {'deleted': {'texture2D': 5}}, 'b': {}}, {'a': {'deleted': {'texture2D': 1}}, 'b': {'deleted': {'texture2D': 1}}})['deleted']
        self.assertEqual((x['baseline'], x['candidate'], x['rose'], x['held']), (5, 2, 1, 1))
        self.assertEqual(x['keys'][0]['key'], 'b')

    def test_another_type_is_another_access(self):
        self.assertEqual(self.loss({'a': {'deleted': {'texture2D': 1}}}, {'a': {'deleted': {'textureCube': 1}}})['deleted']['rose'], 1)

    def test_new_shader_with_a_loss_is_caught(self):
        self.assertEqual(self.loss({}, {'n': {'deleted': {'texture2D': 1}}})['deleted']['rose'], 1)

    def test_loss_levels(self):
        def grade(base, cand):
            levels, known = regress.collections.defaultdict(list), []
            regress.loss_levels(self.loss(base, cand), levels, known)
            return levels, known
        levels, known = grade({'a': {}}, {'a': {'deleted': {'texture2D': 1}}})
        self.assertIn('1 shaders with more bindless accesses the translator deleted than in the baseline', levels['NEW-FAIL']); self.assertEqual(known, [])
        levels, known = grade({'a': {'lost': {'layer': 1}}}, {'a': {'lost': {'layer': 1}}})
        self.assertEqual(levels['NEW-FAIL'], []); self.assertEqual(known, ['1 shaders with extra entry points the library built without'])
        levels, known = grade({'a': {'deleted': {'texture2D': 3}}}, {'a': {'deleted': {'texture2D': 1}}})
        self.assertEqual(levels['NEW-FAIL'], []); self.assertEqual(levels['CHANGED'], ['bindless accesses the translator deleted: 3 → 1'])

    def test_check_fails_on_a_new_loss_and_the_report_names_the_shader(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            root = Path(td)
            a = NS(baseline='base', candidate='cand', no_smoke=True, rewrite=False, quick=False)
            stack.enter_context(patch.object(regress, 'Tree', return_value=NS(id='tree')))
            stack.enter_context(patch.object(regress, 'rewriter_key', return_value='same'))
            baseline = {'kind': 'nvn', 'ok': 1, 'total': 1, 'failed': 0, 'shaders': {'0123456789abcdef': {'st': 'ok'}}}
            candidate = {'kind': 'nvn', 'ok': 1, 'total': 1, 'failed': 0, 'shaders': {'0123456789abcdef': {'st': 'ok', 'lost': {'layer': 1}}}}
            stack.enter_context(patch.object(regress, 'chain_build', side_effect=[(baseline, root), (candidate, root)]))
            stack.enter_context(patch.object(regress, 'new_report', return_value={'games': {}}))
            finish = stack.enter_context(patch.object(regress, 'finish', return_value=1))
            stack.enter_context(patch.object(regress, 'say'))
            regress.cmd_check(a, [NS(id='game', name='game')])
            gr = finish.call_args.args[0]['games']['game']
            self.assertEqual(gr['status'], 'NEW-FAIL')
            md = regress.report_md({'baseline': None, 'candidate': None, 'command': 'chain', 'mode': 'chain', 'status': 'NEW-FAIL', 'machine': {'chip': 'x', 'macos': 'x', 'xcode': 'x'}, 'secs': 1, 'games': {'game': {'secs': {}, **gr}}})
            self.assertIn('`0123456789abcdef`', md); self.assertIn('extra entry points', md)

    def test_report_md_flags_unexercised_chain_change(self):
        def make_rep(base_chain, cand_chain, changed_msl=0, changed_shaders=0):
            return {
                'baseline': None, 'candidate': None, 'command': 'check', 'mode': 'quick', 'status': 'PASS',
                'machine': {'chip': 'x', 'macos': 'x', 'xcode': 'x'}, 'secs': 1,
                'games': {'040041E0212AE000': {
                    'name': 'Fast Fusion', 'status': 'PASS', 'reasons': [], 'known': [], 'secs': {},
                    'chain': {
                        'kind': 'nvn',
                        'baseline': {'ok': 10, 'total': 10, 'chain': base_chain},
                        'candidate': {'ok': 10, 'total': 10, 'chain': cand_chain},
                        'newly_failing': [], 'added_failing': [], 'newly_passing': [],
                        'changed': {'msl': changed_msl, 'reflection': changed_shaders - changed_msl, 'variants': 0, 'shaders': changed_shaders, 'keys': []},
                    },
                }},
            }
        md_unexercised = regress.report_md(make_rep('aaaaaaaaaaaa', 'bbbbbbbbbbbb', 0, 0))
        self.assertIn('| 0 (unexercised) |', md_unexercised)
        self.assertIn('did not exercise the chain change', md_unexercised)
        md_same_chain = regress.report_md(make_rep('aaaaaaaaaaaa', 'aaaaaaaaaaaa', 0, 0))
        self.assertNotIn('unexercised', md_same_chain)
        md_refl_only = regress.report_md(make_rep('aaaaaaaaaaaa', 'bbbbbbbbbbbb', 0, 2))
        self.assertNotIn('unexercised', md_refl_only)

    def test_read_log_and_report_md_prebuild_prewarm(self):
        both_log = (
            '[dm] [nvn-mtl] pipeline prebuild: 1000 of 9591 pairs, 900 built, 100 already archived, 0 left to the draws, 0 failed, 12 s\n'
            '[dm] [nvn-mtl] pipeline prebuild done: 9591 pairs, 9591 bases built, 0 already archived, 0 left to the draws, 0 failed, 104.4 s; 0 times\n'
            '[dm] [nvn-mtl] pipeline prebuild: 2000 of 14164 prewarm lines, 1800 bases compiled, 50 already archived, 1 failed, 10 s\n'
            "[dm] [nvn-mtl] pipeline prebuild: the prewarm lists' 14164 lines in 95.4 s: 13739 render pipelines "
            '(bases 13469 compiled, 270 already archived), 236 compute, 15 mesh, 2 failed\n'
        )
        _, _, _, pb = regress.read_log(both_log)
        self.assertEqual(pb['pairs'], 9591.0)
        self.assertEqual(pb['built'], 9591.0)
        self.assertEqual(pb['secs'], 104.4)
        self.assertTrue(pb['done'])
        self.assertEqual(pb['prewarm'], {
            'lines': 14164.0, 'secs': 95.4, 'render': 13739.0, 'compiled': 13469.0, 'archived': 270.0,
            'compute': 236.0, 'mesh': 15.0, 'creation_failures': 2.0, 'done': True,
        })
        pb_full = pb | {'wall_s': 200.0, 'exit': 0, 'hang': False, 'hang_sample': None}
        # Creation failures before host recovery do not fail the run.
        self.assertEqual(regress.run_failures({'exit': None, 'max_frame': 500, 'reached': True, 'prebuild': pb_full}, {'reach': None}), [])

        # Prewarm-only progress sample (including legacy "from the archives" wording): no bogus pair counters.
        prog_log = '[dm] [nvn-mtl] pipeline prebuild: 2000 of 4000 prewarm lines, 1800 bases compiled, 12 from the archives, 1 failed, 10 s\n'
        _, _, _, pb_prog = regress.read_log(prog_log)
        self.assertNotIn('built', pb_prog)
        self.assertEqual(pb_prog['prewarm'], {
            'at': 2000.0, 'lines': 4000.0, 'compiled': 1800.0, 'archived': 12.0, 'creation_failures': 1.0, 'secs': 10.0, 'done': False,
        })
        legacy_summary = (
            "[dm] [nvn-mtl] pipeline prebuild: the prewarm lists' 50 lines in 3.5 s: 40 render pipelines "
            '(bases 30 compiled, 10 from the archives), 5 compute, 2 mesh, 0 failed\n'
        )
        _, _, _, pb_legacy = regress.read_log(legacy_summary)
        self.assertEqual(pb_legacy['prewarm']['archived'], 10.0)
        self.assertTrue(pb_legacy['prewarm']['done'])

        rep = {
            'baseline': None, 'candidate': None, 'command': 'check', 'mode': 'full', 'status': 'PASS',
            'machine': {'chip': 'x', 'macos': 'x', 'xcode': 'x'}, 'secs': 1,
            'games': {'0400C3F00006E000': {
                'name': 'Mario Kart World', 'status': 'PASS', 'reasons': [], 'known': [], 'secs': {},
                'smoke': {
                    'route': {'reach': None},
                    'baseline': [
                        {'exit': None, 'max_frame': 500, 'reached': True, 'prebuild': {'wall_s': 104.4, 'exit': 0, 'built': 9591.0, 'failed': 0.0, 'secs': 104.4}},
                        {'exit': None, 'max_frame': 500, 'reached': True, 'prebuild': {'wall_s': 1.2, 'exit': 0}},
                    ],
                    'candidate': [
                        {'exit': None, 'max_frame': 500, 'reached': True, 'prebuild': pb_full},
                        {'exit': None, 'max_frame': 500, 'reached': True, 'prebuild': pb_prog | {'wall_s': 10.0, 'exit': None}},
                    ],
                },
            }},
        }
        md = regress.report_md(rep)
        self.assertIn('prebuild 200.0 s (9591 bases built from pairs in 104.4 s, 0 pairs failed), '
                      '14164 prewarm lines in 95.4 s (13469 render bases compiled, 270 archive hits, 2 creation failures before recovery)', md)
        self.assertIn('prebuild 10.0 s, last sample 2000/4000 prewarm lines in 10 s '
                      '(1800 render bases compiled, 12 archive hits, 1 creation failures before recovery)', md)
        self.assertIn('prebuild 104.4 s (9591 bases built from pairs in 104.4 s, 0 pairs failed), fps', md)
        self.assertIn('prebuild 1.2 s, fps', md)
        self.assertNotIn('0 built, 0 failed', md)

    def test_smoke_diff(self):
        route = {'reach': (100, 30.0)}
        shot = {'dhash': '0f0f0f0f0f0f0f0f', 'rgb16': '10' * 768}
        base = [{'exit': None, 'max_frame': 500, 'reached': True, 'fps': 60, 'frame_p99': 17, 'peak_footprint_mb': 4000, 'prepare_s': 1.0, 'red': {'a #': 2}, 'shots': {'45': shot}}]
        same = [dict(base[0])]
        lv, known, d = regress.smoke_diff(base, same, route)
        self.assertFalse(lv['NEW-FAIL'] or lv['REGRESSION'] or lv['CHANGED'], lv)
        bad = [dict(base[0], exit=-11, crash={'signal': 'SIGSEGV'}, red={'a #': 1, 'b #': 3}, fps=40, shots={'45': {'dhash': 'f0f0f0f0f0f0f0f0', 'rgb16': '80' * 768}})]
        lv, known, d = regress.smoke_diff(base, bad, route)
        self.assertTrue(any('crash' in x for x in lv['NEW-FAIL']), lv)
        self.assertTrue(any('RED' in x for x in lv['REGRESSION']) and any('fps' in x for x in lv['REGRESSION']) and any('screenshot' in x for x in lv['REGRESSION']), lv)
        self.assertEqual(d['new_red'], [{'text': 'b #', 'count': 3}])
        lv, known, d = regress.smoke_diff(bad, bad, route)   # a failure the baseline has too is known, not new
        self.assertFalse(lv['NEW-FAIL']); self.assertTrue(known)
        slow = [dict(base[0], reached=False, max_frame=90)]   # the reach missed in both, each run with its own max frame: known, not new
        lv, known, d = regress.smoke_diff(slow, [dict(slow[0], max_frame=95)], route)
        self.assertFalse(lv['NEW-FAIL'], lv); self.assertEqual(known, ['frame 100 not reached by 30 s (max 95)'])
        self.assertTrue(regress.smoke_diff(base, slow, route)[0]['NEW-FAIL'])   # missed only in the candidate: new
        segv, abrt = [dict(base[0], exit=-11, crash={'signal': 'SIGSEGV'})], [dict(base[0], exit=-6, crash={'signal': 'SIGABRT'})]
        self.assertTrue(regress.smoke_diff(segv, abrt, route)[0]['NEW-FAIL'])   # a crash with another signal is new
        q1, q139 = [dict(base[0], exit=1)], [dict(base[0], exit=139)]
        self.assertTrue(regress.smoke_diff(q1, q139, route)[0]['NEW-FAIL'])   # so is an exit with another status
        self.assertFalse(regress.smoke_diff(q1, [dict(base[0], exit=1)], route)[0]['NEW-FAIL'])
        quit0 = [dict(base[0], exit=0)]   # the game ended by itself before the route did: a failure even with exit status 0
        self.assertTrue(any('exited before the end' in x for x in regress.smoke_diff(base, quit0, route)[0]['NEW-FAIL']))

    def test_route_capture_frame(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / 'smoke.tsv'
            f.write_text('save\tnew\nsecs\t40\n')
            self.assertIsNone(regress.read_route(f)['capture'])
            f.write_text('save\tnew\nsecs\t40\ncapture\t3000\n')
            self.assertEqual(regress.read_route(f)['capture'], 3000)

    def test_parse_replays(self):
        live, other = 'a' * 64, 'b' * 64
        text = (f'replay 1: digest {live} == live {live} (1920x1080 format 70); submit CPU 1 ms\nMATCH: the replayed frame equals the live frame\n'
                f'replay 2: 97 pixels differ from the live frame (largest byte difference 46, x 1648-1676 y 739-746)\n'
                f'replay 2: digest {other} != live {live} (1920x1080 format 70); submit CPU 1 ms\n'
                f'replay 3: digest {other} != live {live} (1920x1080 format 70)\n2 of 3 fresh replays match the live frame (within 100 pixels)\n')
        r = regress.parse_replays(text)
        self.assertEqual([x['index'] for x in r], [1, 2, 3])
        self.assertEqual((r[0]['same'], r[0]['pixels']), (True, 0))
        self.assertEqual((r[1]['same'], r[1]['pixels'], r[1]['largest'], r[1]['box']), (False, 97, 46, [1648, 1676, 739, 746]))
        self.assertIsNone(r[2]['pixels'])   # a capture without the live pixels: compared by digest only

    def test_replay_grade(self):
        live = 'a' * 64
        def res(*px, exit=None, red=()):
            xs = [{'digest': live if p == 0 else f'{p:064x}', 'same': p == 0, 'live': live, 'pixels': p, 'largest': 9 if p else 0, 'box': [0, 1, 0, 1] if p else None} for p in px]
            return {'exit': exit if exit is not None else 0 if all(p <= 120 for p in px) else 1, 'replays': xs, 'red': list(red)}
        lv, known = regress.replay_grade(res(0, 0, 0), res(0, 0, 0), 0)
        self.assertFalse(any(lv.values()), lv)
        lv, known = regress.replay_grade(res(0, 97), res(124, 157), 124)   # a noisy capture: other frames within the tolerance (twice the noise) are no change
        self.assertFalse(any(lv.values()), lv)
        lv, known = regress.replay_grade(res(0, 0), res(0, 3), 0)   # an exact one: any other frame is a regression
        self.assertTrue(lv['REGRESSION'], lv)
        lv, known = regress.replay_grade(res(0, 97), res(0, 500), 124)
        self.assertTrue(lv['REGRESSION'], lv)
        lv, known = regress.replay_grade(res(500), res(600), 124)   # beyond the tolerance in both: known, the difference shown
        self.assertFalse(lv['REGRESSION']); self.assertTrue(known and lv['CHANGED'])
        lv, known = regress.replay_grade(res(0), res(exit=2, red=['[RED] nvn_replay: program #3 ...']), 0)
        self.assertTrue(any('capture' in x for x in lv['ERROR']), lv)
        lv, known = regress.replay_grade(res(0), res(exit=-11), 0)
        self.assertTrue(lv['NEW-FAIL'], lv)

    def test_status_order(self):
        self.assertEqual(regress.worst('PASS', 'CHANGED', 'REGRESSION'), 'REGRESSION'); self.assertEqual(regress.worst('NEW-FAIL', 'ERROR'), 'ERROR')

    def test_selection_keeps_games_without_routes(self):
        games = [NS(id='a', name='routed', kind='nvn', derived=False, route=lambda: {'save': 'new'}), NS(id='b', name='unrouted', kind='nvn', derived=False, route=lambda: None)]
        with patch.object(regress, 'find_games', return_value=games), patch.object(regress, 'say'):
            self.assertEqual(regress.select(NS(games=None)), games)

    def test_no_smoke_checks_every_chain_without_building_hosts(self):
        route = {'save': 'new', 'keys': '1:A', 'secs': 20, 'quick': 10, 'reach': (1, 5)}
        games = [NS(id='a', name='routed', route=lambda: route), NS(id='b', name='unrouted', route=lambda: None)]
        tree = NS(id='tree')
        manifest = {'kind': 'nvn', 'shaders': {}, 'failed': 0}
        a = NS(baseline='base', candidate='cand', no_smoke=True, rewrite=False, quick=True, runs=1)
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            stack.enter_context(patch.object(regress, 'ROOT', Path(td)))
            stack.enter_context(patch.object(regress, 'Tree', return_value=tree))
            stack.enter_context(patch.object(regress, 'rewriter_key', return_value='same'))
            chain = stack.enter_context(patch.object(regress, 'chain_build', return_value=(manifest, Path(td))))
            hosts = stack.enter_context(patch.object(regress, 'artifacts', side_effect=AssertionError('a static check built a host')))
            smoke = stack.enter_context(patch.object(regress, 'smoke_series', side_effect=AssertionError('a static check ran a game')))
            stack.enter_context(patch.object(regress, 'new_report', return_value={'games': {}}))
            finish = stack.enter_context(patch.object(regress, 'finish', return_value=0))
            stack.enter_context(patch.object(regress, 'say'))
            self.assertEqual(regress.cmd_check(a, games), 0)
            self.assertEqual(chain.call_count, 4)
            hosts.assert_not_called(); smoke.assert_not_called()
            self.assertEqual([g['status'] for g in finish.call_args.args[0]['games'].values()], ['PASS', 'PASS'])

    def test_prune_chains(self):   # the 3 used last, the recent and the stored baselines' stay; a build in use and other names are never touched
        with tempfile.TemporaryDirectory() as td:
            g = NS(id='game', kind='nvn', folder=Path(td)); root = regress.game_root(g) / 'chain'; root.mkdir(parents=True); old = time.time() - 30 * 86400
            def build(i, when):
                p = root / f'nvn-{i:012x}-in-k'; p.mkdir(); (p / 'f').write_text('x'); (root / f'{p.name}.lock').write_text('')
                os.utime(root / f'{p.name}.lock', (when, when)); os.utime(p, (when, when)); return p
            builds = [build(i, old - i * 3600) for i in range(8)]
            recent = build(99, time.time() - 3600)
            (root / 'mine').mkdir()
            b = regress.game_root(g) / 'baselines/abc'; b.mkdir(parents=True); (b / 'chain.json').write_text(json.dumps({'key': builds[6].name}))
            with open(root / f'{builds[7].name}.lock', 'a') as held, patch.object(regress, 'say'):
                fcntl.flock(held, fcntl.LOCK_EX)
                gone = regress.prune_chains(g)
            self.assertEqual(sorted(gone), sorted(p.name for p in builds[2:6]))   # builds[0:2] and recent are the 3 used last, 6 is a baseline's, 7 is held
            self.assertEqual(sorted(p.name for p in root.iterdir() if p.is_dir()), sorted(['mine', recent.name, builds[0].name, builds[1].name, builds[6].name, builds[7].name]))
            self.assertFalse((root / f'{builds[2].name}.lock').exists())

    def test_reused_chain_rechecks_current_interface(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); g = NS(id='game', kind='nvn', folder=root)
            out = regress.game_root(g) / 'chain/key'; out.mkdir(parents=True)
            (out / 'manifest.json').write_text(json.dumps({'kind': 'nvn', 'interface': {'bad': []}}))
            current = {'bad': [{'vs': 'new-pair'}]}
            with patch.object(regress, 'ROOT', root), patch.object(regress, 'chain_key', return_value=('v', 'i', 'key')), patch.object(regress, 'interface_check', return_value=current) as check:
                manifest, _ = regress.chain_build(NS(path=root), g, NS(tools_fp='', jobs=1))
            check.assert_called_once()
            self.assertEqual(manifest['interface'], current)

    def test_variant_hash_ignores_chain_stamps(self):   # 2026-10-31: DKC Tropical Freeze reported 720 changed shaders whose variants differed only in the stamps
        k = '0123456789abcdef'
        def lib(td, chain='c1', compiler='x1', bindings=(0,), msl='kernel void main0() {}', pull=b'\x01'):
            d = Path(td); stamp = {'chain': chain, 'chain_metal': 'mac', 'chain_compiler': compiler}
            (d / '_b_build.json').write_text(json.dumps([{'key': k, 'st': 'ok'}]))
            (d / f'{k}_b.json').write_text(json.dumps({'key': k + '_b', **stamp}))
            (d / f'{k}_bg0.json').write_text(json.dumps({'key': k + '_bg0', 'bindings': list(bindings), **stamp}))
            (d / f'{k}_bg0.metal').write_text(msl)
            (d / f'{k}_bp.metallib').write_bytes(pull)   # pull variants leave only their metallib here
            return regress.nvn_manifest(d, 1)[k]['var']
        def var(**kw):
            with tempfile.TemporaryDirectory() as td: return lib(td, **kw)
        base = var()
        self.assertEqual(var(chain='c2', compiler='x2'), base)
        for change in ({'bindings': (1,)}, {'msl': 'kernel void main0() { }'}, {'pull': b'\x02'}):
            self.assertNotEqual(var(**change), base, change)

    def test_reused_manifest_of_older_hashes_is_hashed_again(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); g = NS(id='game', kind='nvn', folder=root)
            out = regress.game_root(g) / 'chain/key'; (out / 'b-v').mkdir(parents=True)
            (out / 'b-v/_b_build.json').write_text('[]')
            (out / 'manifest.json').write_text(json.dumps({'kind': 'nvn', 'shaders': {'old': {}}, 'interface': {'bad': []}}))
            fresh = {'k': {'st': 'ok', 'var': 'new'}}
            with patch.object(regress, 'ROOT', root), patch.object(regress, 'chain_key', return_value=('v', 'i', 'key')), \
                    patch.object(regress, 'interface_check', return_value={'bad': []}), patch.object(regress, 'nvn_manifest', return_value=fresh) as hashed:
                manifest, _ = regress.chain_build(NS(path=root), g, NS(tools_fp='', jobs=1))
                self.assertEqual((manifest['shaders'], manifest['hashes']), (fresh, regress.NVN_HASHES))
                self.assertEqual(json.loads((out / 'manifest.json').read_text())['hashes'], regress.NVN_HASHES)
                regress.chain_build(NS(path=root), g, NS(tools_fp='', jobs=1))
            hashed.assert_called_once()   # a manifest of the current hashes is reused as it is
            self.assertTrue((out / 'b-v').is_dir())   # a revision from before shader_lib.py: its host reads only the folder

    def test_chain_builds_keep_their_own_cache_without_adopting_players_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); build = root / 'build'; g = NS(id='game', kind='nvn', folder=root, build=build)
            new = root / 'new'; (new / 'dm/tools').mkdir(parents=True); (new / 'dm/tools/shader_cache.py').write_text('')
            with patch.object(regress, 'ROOT', root):
                own = regress.game_root(g)
                self.assertEqual(regress.chain_cache(NS(path=new), g), own / 'cas.db')   # no player's build yet
                old = build / 'shader/cache/cas/metallib/mac/ab'; old.mkdir(parents=True); (old / 'abcd.metallib').write_bytes(b'compiled')
                self.assertEqual(regress.chain_cache(NS(path=new), g), own / 'cas.db')
                self.assertEqual((old / 'abcd.metallib').read_bytes(), b'compiled')
                self.assertFalse((build / 'shader/cache/cas.db').exists())
                s = regress.shader_cache.Store(build / 'shader/cache/cas.db'); s.put('metallib/mac/abcd.metallib', b'compiled'); s.close()
                self.assertEqual(regress.chain_cache(NS(path=new), g), own / 'cas.db')
                self.assertEqual(regress.chain_cache(NS(path=root / 'revision-from-before'), g), own / 'cas')   # its dmsh_build.py wants a folder

    def test_shader_cache_budget_scales_with_largest_library_and_can_be_overridden(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); g = NS(id='game', folder=root, build=root / 'build')
            a = NS(shader_cache_gb=None)
            self.assertEqual(regress.shader_cache_limit(g, a), 8 << 30)
            normal = g.build / 'shader/cache/b-normal.img'; normal.parent.mkdir(parents=True)
            with normal.open('wb') as f: f.truncate(13 << 30)   # sparse: no shader bytes or disk allocation
            self.assertEqual(regress.shader_cache_limit(g, a), 52 << 30)
            newer = regress.game_root(g) / 'chain/new/b-new.img'; newer.parent.mkdir(parents=True)
            with newer.open('wb') as f: f.truncate(15 << 30)
            self.assertEqual(regress.shader_cache_limit(g, a), 60 << 30)
            a.shader_cache_gb = 3.5
            self.assertEqual(regress.shader_cache_limit(g, a), int(3.5 * (1 << 30)))
        for value in ('0', '-1', 'nan', 'inf', 'not a number'):
            with self.assertRaises(regress.argparse.ArgumentTypeError): regress.shader_cache_gb(value)

    def test_legacy_cache_is_bounded_and_only_regression_legacy_files_are_adopted(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); g = NS(id='game', kind='nvn', folder=root, build=root / 'build')
            own = regress.game_root(g); own.mkdir(parents=True); a = NS(shader_cache_gb=1 / 1024)
            legacy = own / 'cas'
            with patch.object(regress, 'say'):
                with regress.regression_cache(NS(path=root / 'old'), g, a):
                    regress.tree_tar.unpack(legacy)
                    legacy.mkdir(); (legacy / 'large').write_bytes(os.urandom(2 << 20))
                self.assertFalse(legacy.exists()); self.assertFalse((own / 'cas.tar').exists())
                old = legacy / 'metallib/mac/ab'; old.mkdir(parents=True); (old / 'abcd.metallib').write_bytes(b'compiled')
                tree = root / 'new'; (tree / 'dm/tools').mkdir(parents=True); (tree / 'dm/tools/shader_cache.py').touch()
                with regress.regression_cache(NS(path=tree), g, a): pass
            self.assertFalse(legacy.exists())
            s = regress.shader_cache.Store(own / 'cas.db'); self.addCleanup(s.close)
            self.assertEqual(s.get('metallib/mac/abcd.metallib'), b'compiled')
            self.assertFalse(g.build.exists())

    def test_reused_chain_enforces_lowered_cache_limit(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); g = NS(id='game', kind='nvn', folder=root, build=root / 'build')
            tree = root / 'tree'; (tree / 'dm/tools').mkdir(parents=True); (tree / 'dm/tools/shader_cache.py').touch()
            cache = regress.game_root(g) / 'cas.db'; s = regress.shader_cache.Store(cache)
            for i in range(12): s.put(f'metallib/mac/{i}.metallib', os.urandom(200000), i)
            s.close()
            out = regress.game_root(g) / 'chain/key'; out.mkdir(parents=True)
            (out / 'manifest.json').write_text(json.dumps({'kind': 'nvn', 'hashes': regress.NVN_HASHES, 'interface': {'bad': []}}))
            with patch.object(regress, 'chain_key', return_value=('v', 'i', 'key')), patch.object(regress, 'interface_check', return_value={'bad': []}), patch.object(regress, 'say'):
                regress.chain_build(NS(path=tree), g, NS(jobs=1, tools_fp='', shader_cache_gb=1 / 1024))
            self.assertLessEqual(cache.stat().st_size, 1 << 20)

    def test_chain_runner_reuses_normal_cache_read_only_and_shares_new_results_across_runs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); build = root / 'build'; tree = root / 'tree'; tools = tree / 'dm/gfx/tools'; tools.mkdir(parents=True)
            (tree / 'dm/tools').mkdir(parents=True)
            (tree / 'dm/tools/shader_cache.py').write_text('raise AssertionError("old cache module loaded")\n')
            (tree / 'dm/tools/shader_lib.py').touch()
            normal = build / 'shader/cache/cas.db'; s = regress.shader_cache.Store(normal)
            s.put('metallib/mac/normal.metallib', b'normal'); s.close(); before = normal.read_bytes()
            (tools / 'dmsh_build.py').write_text('''import atexit, json, os, shader_cache, sys
from pathlib import Path
s = shader_cache.Store(os.environ['DMSH_CAS']); atexit.register(s.close)
assert s.get('metallib/mac/normal.metallib') == b'normal'
reused = s.has('metallib/mac/new.metallib')
if not reused: s.put('metallib/mac/new.metallib', b'new')
out = Path(sys.argv[2]) / 'b-v'; out.mkdir(parents=True, exist_ok=True)
(out / '_b_build.json').write_text(json.dumps([{'key': '0123456789abcdef', 'st': 'ok', 'err': ''}]))
(out / '0123456789abcdef_b.metal').write_text('kernel void main0() {}')
(out / '0123456789abcdef_b.metallib').write_bytes(s.get('metallib/mac/new.metallib'))
(out / '0123456789abcdef_b.json').write_text('{}')
(out / 'reused.txt').write_text(str(reused))
''')
            g = NS(id='game', kind='nvn', folder=root, build=build, env=lambda t: dict(os.environ), profile_dir=lambda t: root / 'profile')
            a = NS(jobs=1, tools_fp='', shader_cache_gb=None)
            def run(cmd, log, cwd, env, args, what):
                r = regress.sh(cmd, cwd=cwd, env=env); log.write_text(r.stdout + r.stderr); return r.returncode, 0
            with patch.object(regress, 'chain_key', side_effect=[('v', 'i', 'key1'), ('v', 'i', 'key2')]), patch.object(regress, 'interface_check', return_value={'bad': []}), patch.object(regress, 'run_heavy', side_effect=run), patch.object(regress, 'say'):
                for key, reused in (('key1', 'False'), ('key2', 'True')):
                    manifest, out = regress.chain_build(NS(path=tree, id='revision'), g, a)
                    self.assertEqual((manifest['total'], manifest['ok']), (1, 1))
                    self.assertEqual((regress.shader_lib.view(out / 'b-v') / 'reused.txt').read_text(), reused)
            self.assertEqual(normal.read_bytes(), before)
            s = regress.shader_cache.Store(regress.game_root(g) / 'cas.db'); self.addCleanup(s.close)
            self.assertEqual(s.get('metallib/mac/new.metallib'), b'new')
            self.assertIsNone(s.get('metallib/mac/normal.metallib'))

    def test_a_chain_build_becomes_one_file_with_the_same_hashes(self):
        k = '0123456789abcdef'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); g = NS(id='game', kind='nvn', folder=root)
            out = regress.game_root(g) / 'chain/key'; lib = out / 'b-v'; lib.mkdir(parents=True)
            (lib / '_b_build.json').write_text(json.dumps([{'key': k, 'st': 'ok', 'err': ''}]))
            (lib / f'{k}_b.metal').write_text('kernel void main0() {}'); (lib / f'{k}_b.metallib').write_bytes(b'lib')
            (lib / f'{k}_b.json').write_text(json.dumps({'chain': 'v', 'bindings': []})); (lib / f'{k}_bp.metallib').write_bytes(b'pull')
            folder = regress.nvn_manifest(lib, 1)
            (out / 'manifest.json').write_text(json.dumps({'kind': 'nvn', 'shaders': folder, 'hashes': regress.NVN_HASHES, 'interface': {'bad': []}}))
            tree = root / 'tree'; (tree / 'dm/tools').mkdir(parents=True); (tree / 'dm/tools/shader_lib.py').write_text('')
            with patch.object(regress, 'ROOT', root), patch.object(regress, 'chain_key', return_value=('v', 'i', 'key')), patch.object(regress, 'interface_check', return_value={'bad': []}):
                regress.chain_build(NS(path=tree), g, NS(tools_fp='', jobs=1))
            self.assertFalse(lib.exists()); self.assertTrue((out / 'b-v.img').is_file())
            self.assertEqual(regress.nvn_manifest(regress.shader_lib.view(lib), 1), folder)
            self.assertEqual(str(regress.chain_lib(out)), str(out / 'b-v.img'))

    def test_smoke_requires_prebuild_and_screenshots(self):
        route = {'reach': (100, 10.0), 'shots': [8]}
        good = {'exit': None, 'max_frame': 500, 'reached': True, 'prebuild': {'exit': 0, 'done': True, 'failed': 0},
                'shots': {'8': {'dhash': '0' * 16, 'rgb16': '00' * 768}}}
        for prebuild in ({'exit': -11, 'hang': False}, {'exit': None, 'hang': False}, {'exit': 0, 'done': False}):
            with self.subTest(prebuild=prebuild):
                bad = dict(good, prebuild=prebuild)
                self.assertTrue(regress.smoke_diff([good], [bad], route)[0]['NEW-FAIL'])
        self.assertTrue(regress.smoke_diff([good], [dict(good, shots={})], route)[0]['NEW-FAIL'])
        self.assertTrue(regress.run_failures({'exit': None, 'max_frame': -1, 'reached': False}, {'reach': None}))

    def test_smoke_detects_archive_profile_mismatches(self):
        # The harness makes its own archive, so a profile/runtime mismatch must also fail without a bundled archive.
        depth = '[dm] [nvn-mtl] depth mode: near=0, vertex shaders use the main0_z entry\n'
        rejected = ('[dm] [nvn-mtl] pipeline archive bundled with the app: made for chain b3ca4b7c621f; depth near=-w; '
                    'pairs 255241 f6cf106d01da3da8, this run needs chain b3ca4b7c621f; depth near=0; pairs 255241 f6cf106d01da3da8: '
                    'the device builds the bases it does not hold (the game\'s depth mode is not the one built for: the profile key depth_mode)\n')
        cases = [(False, depth, 'profile depth_mode gl'), (True, depth, None),
                 (True, '[dm] [nvn] depth mode near=-w (GL)\n', 'profile depth_mode zero'),
                 (True, depth + rejected, 'bundled pipeline archive stamp'),
                 (True, depth + rejected.replace('depth near=-w', 'depth near=0').replace('made for chain b3ca4b7c621f', 'made for chain old'), 'bundled pipeline archive stamp'),
                 (True, depth + '[dm] [nvn-mtl] pipeline archive bundled with the app: made for (no prebuilt.tsv), this run needs chain current; depth near=0: the device builds the bases it does not hold\n', 'bundled pipeline archive stamp'),
                 (False, '', None), (False, '[dm] [nvn] depth mode near=-w (GL)\n', None),
                 (True, depth + '[dm] [nvn-mtl] pipeline archive bundled with the app: holds the bases of every shader pair (16 of 16 probed bases found, 26.0 ms)\n', None)]
        route = dict(secs=10, quick=10, prebuild='off', keys='', reach=None, shots=[], hang=20)
        for zero, text, failure in cases:
            with self.subTest(zero=zero, text=text), tempfile.TemporaryDirectory() as td:
                out = Path(td)
                def watched(cmd, env, cwd, log, *args, text=text, **kw):
                    log.write_text(text)
                    return dict(exit=None, hang_at_s=None, hang_sample=None, first_frame_s=1, max_frame=500, peak_mb=100, busy=False, presents=[])
                with patch.object(regress, 'run_env', return_value=({}, None)), patch.object(regress, 'run_watched', watched):
                    run = regress.smoke_run(NS(kind='nvn', id='game', get_depth_zero=zero), None,
                                            dict(host='host', modules='modules', host_key='h', modules_key='m'), route, True, out, None)
                failures = regress.run_failures(run, route)
                if failure:
                    self.assertTrue(any(failure in f for f in failures), failures)
                    good = dict(run, pipeline={})
                    self.assertTrue(regress.smoke_diff([good], [run], route)[0]['NEW-FAIL'])
                    self.assertIn('pipeline', regress.public_run(run))
                else: self.assertEqual(failures, [])

    def test_each_candidate_screenshot_is_checked(self):
        route = {'reach': None}
        good = {'exit': None, 'max_frame': 500, 'shots': {'8': {'dhash': '0' * 16, 'rgb16': '00' * 768}}}
        bad = dict(good, shots={'8': {'dhash': 'f' * 16, 'rgb16': 'ff' * 768}})
        self.assertTrue(regress.smoke_diff([good], [good, bad], route)[0]['REGRESSION'])

    def test_idle_msbuild_workers_do_not_block_measurements(self):
        worker = '/usr/local/share/dotnet/dotnet /sdk/10.0.403/MSBuild.dll /nodemode:1 /nodeReuse:true'
        jobs = [(300, 1, 'S', '0.0', worker),
                (301, 1, 'S', '12.0', worker),
                (302, 1, 'U', '0.0', worker),
                (303, 70, 'S', '0.0', worker),
                (304, 1, 'S', '0.0', '/usr/local/share/dotnet/dotnet build project.csproj'),
                (305, 1, 'S', '0.0', worker.replace('/nodeReuse:true', '/nodeReuse:false'))]
        def process_list(command, **kwargs):
            has_cpu = '%cpu=' in command[-1]
            return NS(stdout='\n'.join(f'{pid} {parent} {state} ' + (f'{cpu} ' if has_cpu else '') + cmd for pid, parent, state, cpu, cmd in jobs))
        with patch.object(regress, 'sh', process_list):
            self.assertEqual(regress.heavy_jobs(), [f'{pid} {cmd}' for pid, _, _, _, cmd in jobs[1:]])

    def test_heavy_jobs_recognizes_harness_descendants_outside_shared_root(self):
        processes = '100 1 S 0.0 python3 /source/scripts/regress.py check\n101 100 S 0.0 python3 /trees/dmsh_build.py\n102 101 R 90.0 metal /games/title-work/regress/tmp/shader.metal\n103 1 R 90.0 metal /another/build.metal\n104 100 R 90.0 make dmhost\n'
        with patch.object(regress, 'sh', return_value=NS(stdout=processes)), patch.object(regress.os, 'getpid', return_value=200):
            self.assertEqual(regress.heavy_jobs(), ['103 metal /another/build.metal', '104 make dmhost'])

    def test_heavy_py_requires_python_interpreter_and_script_boundary(self):
        processes = (
            '400 1 S 0.1 /usr/bin/ssh -o AddressFamily=inet imac caffeinate -is sh -c "python3 dmsh_build.py"\n'
            '401 1 S 0.0 /bin/sh -c ssh -o AddressFamily=inet imac "python3 dmsh_build.py"\n'
            '402 1 S 0.0 caffeinate -is ssh imac "python3 dmsh_build.py"\n'
            '403 1 S 0.0 /usr/bin/vim dm/gfx/tools/dmsh_build.py\n'
            '404 1 S 0.0 python3 -m unittest dm/tools/tests/test_vk_shaders.py\n'
            '405 1 S 0.0 python3 tail.py /tmp/dmsh_build.py.log\n'
            '406 1 R 85.0 python3 /local/dmsh_build.py /pkg /out\n'
            '407 1 R 70.0 /opt/homebrew/Cellar/python@3.15/3.15.3/Frameworks/Python.framework/Versions/3.15/Resources/Python.app/Contents/MacOS/Python /local/own_compilers.py /pkg /out\n'
            '408 1 R 40.0 /opt/homebrew/bin/python3.15 -c sys.argv=["/trees/dm/gfx/tools/vk_shaders.py"]\n'
        )
        with patch.object(regress, 'sh', return_value=NS(stdout=processes)), patch.object(regress.os, 'getpid', return_value=200):
            self.assertEqual(regress.heavy_jobs(), [
                '406 python3 /local/dmsh_build.py /pkg /out',
                '407 /opt/homebrew/Cellar/python@3.15/3.15.3/Frameworks/Python.framework/Versions/3.15/Resources/Python.app/Contents/MacOS/Python /local/own_compilers.py /pkg /out',
                '408 /opt/homebrew/bin/python3.15 -c sys.argv=["/trees/dm/gfx/tools/vk_shaders.py"]',
            ])

    def test_format_dmsh_progress(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'progress.json'
            self.assertIsNone(regress.format_dmsh_progress(p, '0100 shader build', 40))
            p.write_text('null')
            self.assertIsNone(regress.format_dmsh_progress(p, '0100 shader build', 40))
            p.write_text(json.dumps({'step': 'compiling', 'done': 12400, 'total': 19592, 'misses': 3200}))
            self.assertEqual(
                regress.format_dmsh_progress(p, '0100 shader build', 130),
                '    0100 shader build · compiling: 63%, 12,400/19,592 shaders, 3,200 not cached, 2m 10s',
            )
            p.write_text(json.dumps({'step': 'cache check', 'done': 500, 'total': 1000, 'cached': 480}))
            self.assertEqual(
                regress.format_dmsh_progress(p, '0100 shader build', 30),
                '    0100 shader build · cache check: 50%, 500/1,000 shaders, 480 cached, 30s',
            )
            p.write_text(json.dumps({'step': 'cache check', 'done': 100, 'total': 1000, 'cached': 0}))
            self.assertEqual(
                regress.format_dmsh_progress(p, '0100 shader build', 30),
                '    0100 shader build · cache check: 10%, 100/1,000 shaders, 0 cached, 30s',
            )
            p.write_text(json.dumps({'step': 'writing the library image', 'done': 50, 'total': 100, 'unit': 'files', 'bytes': 2097152}))
            self.assertEqual(
                regress.format_dmsh_progress(p, '0100 shader build', 30),
                '    0100 shader build · writing the library image: 50%, 50/100 files, 2.0 MB, 30s',
            )

    def test_run_heavy_reports_dmsh_progress_excluding_paused_time(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td); log = td / 'build.log'; prog = td / 'progress.json'
            prog.write_text(json.dumps({'step': 'compiling', 'done': 50, 'total': 100, 'misses': 10}))
            mono = [0.0]; wall = [100.0]; spoken = []
            # Steps: (1) t=0 unpaused, (2) t=10 paused, (3) t=50 resumed (40s paused, active=10s),
            # (4) t=75 active=35s -> emits progress with elapsed=35s, (5) exits.
            holders = iter([None, 4242, None, None])
            steps = iter([10.0, 40.0, 25.0, 5.0])
            class FakeGroup:
                def __init__(self, *a, **k):
                    self.stragglers = []; self.drain = 1.0
                    self.p = NS(poll=self._poll, wait=self._wait)
                    self.done = False
                def __enter__(self): return self
                def __exit__(self, *a): return False
                def _poll(self): return 0 if self.done else None
                def _wait(self, _):
                    dt = next(steps, None)
                    if dt is None: self.done = True; return 0
                    mono[0] += dt; wall[0] += dt
                    raise subprocess.TimeoutExpired('cmd', _)
                def pause(self): pass
                def resume(self): pass
                def finish(self): return 0
            a = NS(pause_lock=td / 'lock')
            with ExitStack() as es:
                es.enter_context(patch.object(regress.proc_group, 'Group', FakeGroup))
                es.enter_context(patch.object(regress.bench, 'lock_holder', side_effect=lambda _: next(holders, None)))
                es.enter_context(patch.object(regress, 'say', spoken.append))
                es.enter_context(patch.object(regress, 'PROGRESS_BEAT', 30))
                es.enter_context(patch.object(regress.time, 'monotonic', side_effect=lambda: mono[0]))
                es.enter_context(patch.object(regress.time, 'time', side_effect=lambda: wall[0]))
                rc, paused = regress.run_heavy(['dmsh'], log, td, {'DMSH_PROGRESS': str(prog)}, a, '0100 shader build')
            self.assertEqual((rc, paused), (0, 40))
            self.assertTrue(any('0100 shader build · compiling: 50%, 50/100 shaders, 10 not cached, 35s' in s for s in spoken), spoken)

    def test_chain_build_scopes_dmsh_progress_and_does_not_leak_to_gl(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); tree = root / 'tree'; build = root / 'build'
            (tree / 'dm/gfx/tools').mkdir(parents=True)
            (tree / 'dm/gfx/tools/dmsh_build.py').write_text('')
            (build / 'shader/pkg').mkdir(parents=True)
            (build / 'shader/cache').mkdir(parents=True)
            prof = root / 'profile'; prof.mkdir()
            gl_cap = root / 'gl_cap'; gl_cap.mkdir()
            g = NS(id='0100', kind='nvn', folder=root, build=build,
                   env=lambda t: dict(os.environ, DMSH_PROGRESS='/stale/from/outer.json'),
                   profile_dir=lambda t: prof)
            a = NS(jobs=1, tools_fp='', shader_cache_gb=None)
            seen_envs = []
            def fake_heavy(cmd, log, cwd, env, args, what):
                seen_envs.append(env.get('DMSH_PROGRESS'))
                if env.get('DMSH_PROGRESS'):
                    Path(env['DMSH_PROGRESS']).write_text(json.dumps({'step': 'compiling', 'done': 1, 'total': 1}))
                lib = Path(cmd[-1]) / 'b-v'; lib.mkdir(parents=True, exist_ok=True)
                (lib / '_b_build.json').write_text('[]')
                return 0, 0
            def fake_gl(t, game, args, roots, out, env, log, **kw):
                seen_envs.append(env.get('DMSH_PROGRESS'))
                return {}, True, 0
            with ExitStack() as es:
                es.enter_context(patch.object(regress, 'chain_key', return_value=('v', 'i', 'key1')))
                es.enter_context(patch.object(regress, 'supplemental_gl_root', return_value=gl_cap))
                es.enter_context(patch.object(regress, 'interface_check', return_value={'bad': []}))
                es.enter_context(patch.object(regress, 'run_heavy', side_effect=fake_heavy))
                es.enter_context(patch.object(regress, 'build_gl_chain', side_effect=fake_gl))
                es.enter_context(patch.object(regress, 'say'))
                regress.chain_build(NS(path=tree, id='rev'), g, a)
            self.assertEqual(len(seen_envs), 2)
            self.assertIsNotNone(seen_envs[0])
            self.assertIn('progress-key1-', seen_envs[0])
            self.assertFalse(Path(seen_envs[0]).exists())
            self.assertIsNone(seen_envs[1])

    def test_wait_idle_emits_heartbeat(self):
        clock = [0.0]; spoken = []
        def tick(dt): clock[0] += dt
        with ExitStack() as es:
            es.enter_context(patch.object(regress, 'heavy_jobs', side_effect=lambda: ['123 metal build.metal'] if clock[0] < 70 else []))
            es.enter_context(patch.object(regress, 'say', spoken.append))
            es.enter_context(patch.object(regress, 'PROGRESS_BEAT', 30))
            es.enter_context(patch.object(regress.time, 'time', side_effect=lambda: clock[0]))
            es.enter_context(patch.object(regress.time, 'sleep', side_effect=tick))
            self.assertTrue(regress.wait_idle(120))
        self.assertTrue(any('waiting for other jobs to end (' in s for s in spoken), spoken)
        self.assertTrue(any('waiting for other jobs to end: 1m 00s/2m 00s' in s for s in spoken), spoken)

    def test_run_watched_reports_prebuild_and_route_progress(self):
        spoken = []
        with patch.object(regress, 'PROGRESS_BEAT', 30):
            self._run_synthetic_watched(first_at=2.0, limit=35, start_limit=40, shots=(), kind='nvn', say=spoken.append)
        self.assertTrue(any('synthetic: ' in s and '/35s' in s and 'frame ' in s for s in spoken), spoken)

        def run_prebuild(line):
            spoken.clear()
            with tempfile.TemporaryDirectory() as td:
                out = Path(td); log = out / 'prebuild.log'; clock = [0.0]
                class FakeProc:
                    pid = 999
                    returncode = 0
                    def poll(self): return None if clock[0] < 35.0 else 0
                    def send_signal(self, sig): pass
                    def wait(self, timeout=None): return 0
                def tick(dt):
                    clock[0] += dt
                    if clock[0] >= 10.0 and not log.read_text():
                        log.write_text(line)
                a = NS(min_free_gb=0, wait_idle=0, lock=None)
                with ExitStack() as es:
                    es.enter_context(patch.object(regress, 'check_disk'))
                    es.enter_context(patch.object(regress, 'wait_idle', return_value=True))
                    es.enter_context(patch.object(regress, 'take_lock'))
                    es.enter_context(patch.object(regress, 'footprint', return_value=None))
                    es.enter_context(patch.object(regress, 'say', spoken.append))
                    es.enter_context(patch.object(regress, 'PROGRESS_BEAT', 30))
                    es.enter_context(patch.object(regress.subprocess, 'Popen', return_value=FakeProc()))
                    es.enter_context(patch.object(regress.time, 'monotonic', side_effect=lambda: clock[0]))
                    es.enter_context(patch.object(regress.time, 'sleep', side_effect=tick))
                    regress.run_watched(['host'], {}, out, log, a, limit=60, hang=120, kind='prebuild', what='0100 prebuild')
            return list(spoken)

        for line, expected in (
            ('[dm] [nvn-mtl] pipeline prebuild: 2000 of 4000 prewarm lines, 1800 bases compiled, 0 already archived, 0 failed, 10 s\n',
             '0100 prebuild: 50%, 2,000/4,000 pipelines, 1,800 compiled, 30s'),
            ('[dm] [nvn-mtl] pipeline prebuild: 100 of 400 pairs, 80 built, 15 already archived, 5 left to the draws, 2 failed, 10 s\n',
             '0100 prebuild: 25%, 100/400 pipelines, 80 compiled, 2 failed, 30s'),
        ):
            lines = run_prebuild(line)
            self.assertTrue(any(expected in s for s in lines), lines)

    def test_build_profile_runs_only_when_derived_or_unported(self):
        # A provisional profile the NSP script left from before the game's profile was added must not shadow dm/games' (it lacked OCTOPATH TRAVELER 0's tex_dyn_slots and fps_target)
        with tempfile.TemporaryDirectory() as td, patch.object(regress, 'REPO', Path(td) / 'repo'):
            root, gid = Path(td), '0123456789ABCDEF'
            build = root / f'{gid}_build'; (build / 'profile' / gid).mkdir(parents=True); (build / 'profile' / gid / 'game.tsv').write_text('# Provisional game profile\n')
            self.assertTrue(regress.Game(root, build).derived)                       # no profile in dm/games: the provisional one
            (root / 'repo/dm/games' / gid).mkdir(parents=True); (root / 'repo/dm/games' / gid / 'game.tsv').write_text('title_id\t' + gid + '\n')
            self.assertFalse(regress.Game(root, build).derived)                      # a profile in dm/games: it runs, not the leftover guesses
            (build / 'profile' / f'{gid}.derived.key').write_text('key\n')
            self.assertTrue(regress.Game(root, build).derived)                       # derived from it for another version

    def test_chain_key_tracks_shader_package_and_split_pairs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); pkg = root / 'shader/pkg'; pkg.mkdir(parents=True)
            shader = pkg / 'a.bin'; shader.write_bytes(b'original')
            prof = root / 'profile'; prof.mkdir()
            g = regress.Game(root, root / ('0' * 16 + '_build'))
            g.build, g.id, g.kind, g.derived = root, 'game', 'nvn', False
            tree = NS(path=root, py=lambda *args: '["chain", "inputs"]')
            with patch.object(g, 'profile_dir', return_value=prof):
                original = regress.chain_key(tree, g, 'tools')[2]
                shader.write_bytes(b'changed')
                changed = regress.chain_key(tree, g, 'tools')[2]
                (root / 'shader/pso_pairs.tsv').write_text('vertex\tfragment\n')
                paired = regress.chain_key(tree, g, 'tools')[2]
            self.assertNotEqual(original, changed)
            self.assertNotEqual(changed, paired)

    def test_vk_chain_key_tracks_selected_converter_content(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); tools = root / 'dm/gfx/tools'; tools.mkdir(parents=True)
            (tools / 'vk_shaders.py').write_text('def spirv_files(root): return []\n')
            bundled = tools / 'spirv_cross_bin/spirv-cross'; bundled.parent.mkdir()
            bundled.write_bytes(b'bundled converter')
            selected = root / 'override'; selected.write_bytes(b'converter A'); selected.chmod(0o755)
            env = dict(regress.os.environ, SPIRV_CROSS=str(selected))
            g = NS(kind='vk', ver='v0', env=lambda tree: env, shader_roots=list, build=root)
            tree = NS(path=root)
            before = regress.chain_key(tree, g, 'tools')[2]
            selected.write_bytes(b'converter B')
            self.assertNotEqual(before, regress.chain_key(tree, g, 'tools')[2])

    def test_vk_chain_key_tracks_shader_bytes_in_a_folder_and_in_romfs_img(self):   # the image's entries were hashed as "missing": changed bytes kept the key
        import sys; sys.path.insert(0, str(REPO / 'dm/gfx/tools')); import romfs_image
        spirv = lambda tail: (0x07230203).to_bytes(4, 'little') + tail   # SPIR-V's magic: what vk_shaders.spirv_files keeps
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); files = root / 'files' / 'shaders'; files.mkdir(parents=True)
            (root / 'dm').symlink_to(REPO / 'dm')
            shader = files / 'a.spv'; (files / 'readme.txt').write_text('not a shader')
            g = NS(kind='vk', ver='v0', env=lambda tree: dict(regress.os.environ), build=root)
            tree = NS(path=root)
            def key(form, tail):
                shader.write_bytes(spirv(tail))
                if form == 'image': romfs_image.pack(root / 'files', root / 'RomFS.img')
                shader_root = root / 'files' if form == 'folder' else regress.rfs.Path(root / 'RomFS.img')
                g.shader_roots = lambda: [shader_root]
                return regress.chain_key(tree, g, 'tools')[2]
            for form in ('folder', 'image'):
                with self.subTest(form=form):
                    first = key(form, b'original')
                    self.assertEqual(first, key(form, b'original'), 'the same bytes, the same key')
                    self.assertNotEqual(first, key(form, b'changed!'), 'changed bytes under the same name, another key')

    def test_vk_and_gl_chain_keys_track_transitive_helpers_and_min_os(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vk_rels = [str(p.relative_to(REPO)) for p in regress.tool_inputs.layer_tool_files(REPO, 'vk')]
            gl_rels = [str(p.relative_to(REPO)) for p in regress.tool_inputs.layer_tool_files(REPO, 'gl')]
            for rel in set(vk_rels) | set(gl_rels) | {'dm/gfx/tools/dmsh_build.py'}:
                dst = root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((REPO / rel).read_bytes())
            tree = NS(path=root)
            vk_g = NS(kind='vk', ver='v0', env=lambda t: dict(regress.os.environ), shader_roots=list, build=root)
            gl_g = NS(kind='gl', ver='v0', shader_roots=list)
            with patch.dict(os.environ, {}, clear=True), patch.object(regress.shutil, 'which', return_value=None):
                vk_base = regress.chain_key(tree, vk_g, 'tools')[2]
                self.assertEqual(vk_base, regress.chain_key(tree, vk_g, 'tools')[2])
                (root / 'dm/gfx/tools/dmsh_build.py').write_bytes(b'# unrelated\n')
                self.assertEqual(vk_base, regress.chain_key(tree, vk_g, 'tools')[2])
                for rel in ('dm/gfx/tools/vk_geom.py', 'dm/gfx/tools/vk_gro.py', 'dm/gfx/tools/smolv/decode.cpp', 'dm/mac/min_os.mk'):
                    p = root / rel; old = p.read_bytes()
                    p.write_bytes(old + b'\n')
                    self.assertNotEqual(vk_base, regress.chain_key(tree, vk_g, 'tools')[2], rel)
                    p.write_bytes(old)
                    self.assertEqual(vk_base, regress.chain_key(tree, vk_g, 'tools')[2], rel)
                gl_base = regress.chain_key(tree, gl_g, 'tools')[2]
                self.assertEqual(gl_base, regress.chain_key(tree, gl_g, 'tools')[2])
                for rel in ('dm/gfx/tools/mvgl.py', 'dm/gfx/tools/dmsh_chain.py', 'dm/tools/romfs.py', 'dm/mac/min_os.mk'):
                    p = root / rel; old = p.read_bytes()
                    p.write_bytes(old + b'\n')
                    self.assertNotEqual(gl_base, regress.chain_key(tree, gl_g, 'tools')[2], rel)
                    p.write_bytes(old)
                    self.assertEqual(gl_base, regress.chain_key(tree, gl_g, 'tools')[2], rel)

    def test_baseline_context_tracks_route_save_artifacts_and_settings(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); save = root / 'save'; save.mkdir()
            (save / 'data').write_bytes(b'original')
            prof = root / 'profile'; prof.mkdir(); (prof / 'game.tsv').write_text('depth_mode\tgl\n')
            g = NS(build=root / 'build')
            art = {'host_key': 'host', 'modules_key': 'modules', 'manifest': {'key': 'chain'}, 'profile': prof}
            a = NS(env=[], tools_fp='tools', no_hud=False, runs=1, prebuild_limit=100, prebuild_hang=10)
            route = {'save': 'run', 'keys': '', 'secs': 90, 'quick': 60, 'shots': [40]}
            with patch.object(regress, 'save_source', return_value=save):
                original = regress.smoke_context(g, art, route, a, {})
                self.assertEqual(original['checks'], 3)
                self.assertNotEqual(original, regress.smoke_context(g, art, dict(route, shots=[45]), a, {}))
                self.assertNotEqual(original, regress.smoke_context(g, dict(art, host_key='other'), route, a, {}))
                a.env = ['DM_RENDER_SCALE=0.5']
                self.assertNotEqual(original, regress.smoke_context(g, art, route, a, {}))
                a.env = []; (save / 'data').write_bytes(b'changed')
                self.assertNotEqual(original, regress.smoke_context(g, art, route, a, {}))

    def test_baseline_context_tracks_effective_dlc_identity(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); save = root / 'save'; save.mkdir()
            prof = root / 'profile'; prof.mkdir(); (prof / 'game.tsv').write_text('depth_mode\tgl\n')
            build = root / 'build'; build.mkdir()
            g = NS(id='0' * 16, folder=root, build=build, kind='gl', romfs=lambda: build / 'romfs')
            art = {'host_key': 'host', 'modules_key': 'modules', 'manifest': {'key': 'chain'}, 'profile': prof, 'lib': build / 'lib'}
            route = {'save': 'run', 'keys': '', 'secs': 90, 'quick': 60, 'shots': [40]}

            def ctx(env_overrides=(), inherited=None):
                base = {k: v for k, v in os.environ.items() if k != 'DM_AOC_DIR'}
                if inherited is not None: base['DM_AOC_DIR'] = str(inherited)
                a = NS(env=list(env_overrides), tools_fp='tools', no_hud=False, runs=1, prebuild_limit=100, prebuild_hang=10)
                with patch.dict(os.environ, base, clear=True), patch.object(regress, 'save_source', return_value=save):
                    return regress.smoke_context(g, art, route, a, {}), regress.effective_aoc_dir(g, a)

            # 1. No DLC or override -> None
            c_none, eff = ctx()
            self.assertIsNone(eff)
            self.assertIsNone(c_none['aoc'])

            # 2. Inherited DM_AOC_DIR used when build/aoc is absent
            inh = root / 'inh-aoc'; (inh / '1').mkdir(parents=True)
            (inh / '1/marker.bin').write_bytes(b'v1')
            c_inh, eff = ctx(inherited=inh)
            self.assertEqual(eff, str(inh))
            self.assertNotEqual(c_inh, c_none)

            # 3. Build aoc overrides inherited; changing unused inherited dir preserves reuse
            build_aoc = build / 'aoc'; build_aoc.mkdir()
            img1 = build_aoc / '1.img'; img1.write_bytes(b'AAAABBBB')
            c_build, eff = ctx(inherited=inh)
            self.assertEqual(eff, str(build_aoc))
            self.assertNotEqual(c_build, c_inh)
            (inh / '1/marker.bin').write_bytes(b'modified-unused')
            c_build_after_inh_edit, _ = ctx(inherited=inh)
            self.assertEqual(c_build, c_build_after_inh_edit)

            # 4. Replacing packed .img with another of identical size invalidates baseline
            repl = build_aoc / '1.img.new'; repl.write_bytes(b'CCCCDDDD')
            os.replace(repl, img1)
            c_replaced, _ = ctx(inherited=inh)
            self.assertNotEqual(c_build, c_replaced)

            # 5. hle_fs.c aoc_dir() precedence: packed <index>.img wins over legacy <index>/
            (build_aoc / '1').mkdir()
            (build_aoc / '1/legacy.bin').write_bytes(b'unused-while-img-exists')
            self.assertEqual(c_replaced, ctx(inherited=inh)[0])
            # Removing 1.img exposes legacy 1/ directory; editing 1/ invalidates baseline
            img1.unlink()
            c_legacy, _ = ctx(inherited=inh)
            self.assertNotEqual(c_replaced, c_legacy)
            (build_aoc / '1/legacy.bin').write_bytes(b'changed-legacy')
            self.assertNotEqual(c_legacy, ctx(inherited=inh)[0])

            # 6. Explicit --env DM_AOC_DIR=... overrides build/aoc; changing unused build/aoc preserves reuse
            exp = root / 'exp-aoc'; exp.mkdir()
            (exp / '2.img').write_bytes(b'DLC2')
            c_exp, eff = ctx(env_overrides=[f'DM_AOC_DIR={exp}'], inherited=inh)
            self.assertEqual(eff, str(exp))
            (build_aoc / '1/legacy.bin').write_bytes(b'edited-unused-build-aoc')
            self.assertEqual(c_exp, ctx(env_overrides=[f'DM_AOC_DIR={exp}'], inherited=inh)[0])

            # 7. Explicit empty override disables DLC; changing unused build/aoc preserves reuse
            c_off, eff = ctx(env_overrides=['DM_AOC_DIR='], inherited=inh)
            self.assertIsNone(eff)
            self.assertIsNone(c_off['aoc'])
            (build_aoc / '1/legacy.bin').write_bytes(b'edited-again')
            self.assertEqual(c_off, ctx(env_overrides=['DM_AOC_DIR='], inherited=inh)[0])

            # 8. run_env() agrees with effective_aoc_dir() across empty override & explicit override
            with patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != 'DM_AOC_DIR'}, clear=True), \
                 patch.object(regress, 'save_source', return_value=save):
                env_build, _ = regress.run_env(g, art, route, root / 'r1', NS(env=[], no_hud=True))
                self.assertEqual(env_build.get('DM_AOC_DIR'), str(build_aoc))
                env_exp, _ = regress.run_env(g, art, route, root / 'r2', NS(env=[f'DM_AOC_DIR={exp}'], no_hud=True))
                self.assertEqual(env_exp.get('DM_AOC_DIR'), str(exp))
                env_off, _ = regress.run_env(g, art, route, root / 'r3', NS(env=['DM_AOC_DIR='], no_hud=True))
                self.assertNotIn('DM_AOC_DIR', env_off)

    def test_stored_baseline_is_reused_only_with_matching_context(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            root = Path(td); tree = NS(id='tree')
            route = {'reach': None, 'shots': []}
            g = NS(id='game', name='game', folder=root, route=lambda: route)
            a = NS(baseline='base', candidate='cand', no_smoke=False, rewrite=False, quick=True, runs=1)
            art = {'manifest': {'kind': 'nvn', 'shaders': {}, 'failed': 0}}
            good = {'exit': None, 'max_frame': 500, 'shots': {}}
            stack.enter_context(patch.object(regress, 'ROOT', root))
            stack.enter_context(patch.object(regress, 'Tree', return_value=tree))
            stack.enter_context(patch.object(regress, 'rewriter_key', return_value='same'))
            stack.enter_context(patch.object(regress, 'artifacts', return_value=art))
            stack.enter_context(patch.object(regress, 'new_report', side_effect=lambda *args, **kwargs: {'games': {}, 'machine': {}}))
            stack.enter_context(patch.object(regress, 'finish', return_value=0))
            stack.enter_context(patch.object(regress, 'say'))
            context = stack.enter_context(patch.object(regress, 'smoke_context', return_value={'settings': 'a'}))
            smoke = stack.enter_context(patch.object(regress, 'smoke_series', return_value=[good]))
            regress.cmd_check(a, [g])
            self.assertEqual(smoke.call_count, 2)   # baseline and candidate
            smoke.reset_mock(); regress.cmd_check(a, [g])
            self.assertEqual(smoke.call_count, 1)   # candidate only
            smoke.reset_mock(); context.return_value = {'settings': 'b'}; regress.cmd_check(a, [g])
            self.assertEqual(smoke.call_count, 2)   # changed settings record a fresh baseline

    def test_legacy_split_tables_and_package_follow_the_imported_reader(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / 'nsp'
            build = folder / ('0' * 16 + '_build')
            (build / 'shader/pkg').mkdir(parents=True)
            game = regress.Game(folder, build)

            def revision(marker):
                tree = NS(path=root / marker, id=marker)
                profile = tree.path / 'dm/games' / game.id
                profile.mkdir(parents=True)
                (profile / 'game.tsv').write_text('depth_mode\tgl\n')
                tools = tree.path / 'dm/gfx/tools'
                tools.mkdir(parents=True)
                (tools / 'kpka.py').write_text(f'MARKER = {marker!r}\n')
                (tools / 'shader_split.py').write_text(
                    'from pathlib import Path\nimport sys\nfrom kpka import MARKER\n'
                    'Path(sys.argv[4]).mkdir()\nPath(sys.argv[5]).write_text(MARKER)\n')
                return tree

            first, second = revision('first'), revision('second')
            first_profile = game.profile_dir(first)
            second_profile = game.profile_dir(second)
            self.assertEqual((first_profile / 'shader_map.tsv').read_text(), 'first')
            self.assertEqual((second_profile / 'shader_map.tsv').read_text(), 'second')
            self.assertNotEqual(game.pkg_dir(first), game.pkg_dir(second))

    def test_profiles_and_baselines_stay_in_the_game_work_folder(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); folder = root / 'nsp'; folder.mkdir()
            build = folder / ('0' * 16 + '_build'); build.mkdir()
            tree = NS(path=root / 'tree', id='tree')
            source = tree.path / 'dm/games' / ('0' * 16); source.mkdir(parents=True)
            (source / 'game.tsv').write_text('depth_mode\tgl\n')
            g = regress.Game(folder, build)
            prof = g.profile_dir(tree)
            self.assertTrue(prof.is_relative_to(folder / f'{g.id}-work'))
            self.assertTrue(regress.baseline_dir(tree, g).is_relative_to(folder / f'{g.id}-work'))
            (prof / 'c1_full.tsv').write_text('generated\n')
            self.assertFalse((source / 'c1_full.tsv').exists())
            (source / 'game.tsv').write_text('depth_mode\tzero\n')
            self.assertNotEqual(g.profile_dir(tree), prof)
            env = g.env(tree)
            self.assertEqual(env['DM_GAMES_DIR'], str(g.profile_dir(tree).parent))
            self.assertEqual(env['DM_GAMES_FIRST'], '1')

    def test_derived_profile_omits_linked_patches_across_revisions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); gid = '0' * 16; folder = root / 'nsp'; folder.mkdir()
            build = folder / (gid + '_build'); own = build / 'profile' / gid; own.mkdir(parents=True)
            (own / 'game.tsv').write_text('depth_mode\tgl\n')
            (build / 'profile' / f'{gid}.derived.key').write_text('key\n')
            checkout = root / 'checkout/dm/games' / gid; checkout.mkdir(parents=True)
            (checkout / 'patches.py').write_text("CUTS = {'checkout': []}\n")
            (own / 'patches.py').symlink_to(checkout / 'patches.py')   # as derive_profile(shader_only) links it

            # Two distinct revision trees with identical patches.py bytes share the content-keyed
            # profile directory without leaking a symlink from rev1 into rev2 (which would make
            # rev2's patch_nso.py see duplicate CUTS across distinct realpaths).
            rev1 = NS(path=root / 'rev1', id='rev1')
            rev2 = NS(path=root / 'rev2', id='rev2')
            bare = NS(path=root / 'bare', id='bare')
            for tree in (rev1, rev2):
                p = tree.path / 'dm/games' / gid; p.mkdir(parents=True)
                (p / 'patches.py').write_text("CUTS = {'same': []}\n")
            (bare.path / 'dm/games' / gid).mkdir(parents=True)

            g = regress.Game(folder, build); self.assertTrue(g.derived)
            p1, p2, pb = g.profile_dir(rev1), g.profile_dir(rev2), g.profile_dir(bare)
            self.assertEqual(p1, p2)
            self.assertEqual(p1, pb)
            for prof in (p1, p2, pb):
                self.assertFalse((prof / 'patches.py').exists())
                self.assertFalse((prof / 'patches.py').is_symlink())
                self.assertEqual((prof / 'game.tsv').read_text(), 'depth_mode\tgl\n')
            # Each revision's patch_nso.py still sees only its own dm/games/<id>/patches.py (and none in DM_GAMES_DIR).
            for tree, expected in ((rev1, [rev1.path / 'dm/games' / gid / 'patches.py']),
                                   (rev2, [rev2.path / 'dm/games' / gid / 'patches.py']),
                                   (bare, [])):
                dm_dir = Path(g.env(tree)['DM_GAMES_DIR'])
                seen = sorted((tree.path / 'dm/games').glob('*/patches.py')) + sorted(dm_dir.glob('*/patches.py'))
                self.assertEqual([os.path.realpath(p) for p in seen], [os.path.realpath(p) for p in expected])
            # Rewriter cache keys still distinguish revisions whose dm/games/<id>/patches.py differs.
            self.assertEqual(regress.rewriter_key(rev1), regress.rewriter_key(rev2))
            self.assertNotEqual(regress.rewriter_key(rev1), regress.rewriter_key(bare))

            # A dangling symlink in the build's derived profile is also ignored rather than crashing copytree.
            (own / 'patches.py').unlink()
            (own / 'patches.py').symlink_to(root / 'missing/patches.py')
            (own / 'game.tsv').write_text('depth_mode\tzero\n')
            dangling = g.profile_dir(rev1)
            self.assertNotEqual(dangling, p1)
            self.assertFalse((dangling / 'patches.py').exists())
            self.assertFalse((dangling / 'patches.py').is_symlink())
            self.assertEqual((dangling / 'game.tsv').read_text(), 'depth_mode\tzero\n')

    def test_provisional_profile_keeps_regular_patches_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); gid = '0' * 16; folder = root / 'nsp'; folder.mkdir()
            build = folder / (gid + '_build'); own = build / 'profile' / gid; own.mkdir(parents=True)
            (own / 'game.tsv').write_text('depth_mode\tgl\n')
            (own / 'patches.py').write_text("CUTS = {'prov1': []}\n")
            tree = NS(path=root / 'rev', id='rev')
            g = regress.Game(folder, build); self.assertTrue(g.derived)
            p1 = g.profile_dir(tree)
            self.assertTrue((p1 / 'patches.py').is_file())
            self.assertFalse((p1 / 'patches.py').is_symlink())
            self.assertEqual((p1 / 'patches.py').read_text(), "CUTS = {'prov1': []}\n")
            (own / 'patches.py').write_text("CUTS = {'prov2': []}\n")
            p2 = g.profile_dir(tree)
            self.assertNotEqual(p1, p2)
            self.assertEqual((p2 / 'patches.py').read_text(), "CUTS = {'prov2': []}\n")

    def test_vk_roots_include_runtime_capture(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); build = root / ('0' * 16 + '_build')
            romfs = build / 'extract/v0/RomFS'; romfs.mkdir(parents=True)
            (build / 'patched_v0').mkdir()
            capture = romfs.parent / 'vk_capture'; capture.mkdir()
            g = regress.Game(root, build)
            self.assertEqual(g.shader_roots(), [romfs, capture])

    def test_rewriter_uses_original_registered_profile_and_keeps_provisional(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for derived in (False, True):
                with self.subTest(derived=derived):
                    env = {'DM_GAME': 'game', 'DM_GAMES_DIR': '/copied/profile', 'DM_GAMES_FIRST': '1'}
                    g = NS(id='game', folder=root / str(derived), build=root / 'build', ver='v0',
                           patched=root / 'patched_v0', derived=derived, env=lambda tree, config=env: dict(config))
                    tree = NS(id='tree', path=root, py=lambda code, e: 'main')
                    def fake_rewrite(cmd, **kw):
                        out, mod = Path(cmd[3]), cmd[4]
                        (out / f'{mod}.patched.bin').write_bytes(b'patched')
                        (out / f'{mod}.fixups.tsv').write_text('# BUILD_ID\taaa\n')
                        (out / f'{mod}.gates.tsv').write_text('')
                        return NS(p=NS(poll=lambda: 0, returncode=0), finish=lambda: 0, stragglers=[])
                    with patch.object(regress, 'rewriter_key', return_value='key'), patch.object(regress, 'say'), \
                         patch.object(regress.proc_group, 'Group', side_effect=fake_rewrite) as spawn, patch.object(regress.time, 'sleep'):
                        dst, _ = regress.modules_for(tree, g, True, 1)
                    selected = spawn.call_args.kwargs['env']
                    self.assertEqual(selected.get('DM_GAMES_DIR'), env['DM_GAMES_DIR'] if derived else None)
                    self.assertEqual(selected.get('DM_GAMES_FIRST'), '1' if derived else None)
                    self.assertEqual(selected['DM_GAME'], 'game')
                    self.assertTrue((dst / '.done').is_file())

    def test_modules_for_keys_cache_on_inputs_and_verifies_products(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); build = root / 'build'; exefs = build / 'extract/v0/ExeFS'; exefs.mkdir(parents=True)
            (exefs / 'main').write_bytes(b'main-v1')
            prof = root / 'dm/games/game'; prof.mkdir(parents=True)
            (prof / 'game.tsv').write_text('build\tv0\t1.0\tmain=aaa\n')
            g = NS(id='game', folder=root / 'nsp', build=build, ver='v0', patched=build / 'patched_v0', derived=False,
                   env=lambda tree: {'DM_GAME': 'game', 'DM_GAMES_DIR': '/copied/profile', 'DM_GAMES_FIRST': '1'})
            tree = NS(id='tree', path=root, py=lambda code, e: 'main subsdk0')

            def fake_rewrite(cmd, **kw):
                src, out, mod = Path(cmd[2]), Path(cmd[3]), cmd[4]
                data = src.read_bytes()
                (out / f'{mod}.patched.bin').write_bytes(b'patched:' + data)
                (out / f'{mod}.fixups.tsv').write_text('# BUILD_ID\taaa\n')
                (out / f'{mod}.gates.tsv').write_text('')
                return NS(p=NS(poll=lambda: 0, returncode=0), finish=lambda: 0, stragglers=[])

            with patch.object(regress, 'rewriter_key', return_value='rev1'), patch.object(regress, 'say'), \
                 patch.object(regress.proc_group, 'Group', side_effect=fake_rewrite) as spawn, patch.object(regress.time, 'sleep'):
                dst1, key1 = regress.modules_for(tree, g, True, 1)
                self.assertEqual((dst1 / 'main.patched.bin').read_bytes(), b'patched:main-v1')
                self.assertEqual(spawn.call_count, 1)

                # Identical inputs with all products present reuse the cached directory.
                dst_hit, key_hit = regress.modules_for(tree, g, True, 1)
                self.assertEqual((dst_hit, key_hit), (dst1, key1))
                self.assertEqual(spawn.call_count, 1)

                # Deleting any required product invalidates reuse even while .done remains.
                for missing in ('main.patched.bin', 'main.fixups.tsv', 'main.gates.tsv'):
                    with self.subTest(missing=missing):
                        (dst1 / missing).unlink()
                        before = spawn.call_count
                        dst_re, key_re = regress.modules_for(tree, g, True, 1)
                        self.assertEqual((dst_re, key_re), (dst1, key1))
                        self.assertEqual(spawn.call_count, before + 1)
                        self.assertTrue((dst_re / missing).is_file())

                # Replacing main under the same path produces a new cache entry and new bytes.
                (exefs / 'main').write_bytes(b'main-v2')
                dst2, key2 = regress.modules_for(tree, g, True, 1)
                self.assertNotEqual((dst2, key2), (dst1, key1))
                self.assertEqual((dst2 / 'main.patched.bin').read_bytes(), b'patched:main-v2')

                # Adding an ExeFS module or an NRO invalidates the cache and requires its products.
                (exefs / 'subsdk0').write_bytes(b'subsdk0-v1')
                dst3, key3 = regress.modules_for(tree, g, True, 1)
                self.assertNotEqual(key3, key2)
                self.assertEqual((dst3 / 'subsdk0.patched.bin').read_bytes(), b'patched:subsdk0-v1')

                nro_dir = build / 'nro_v0'; nro_dir.mkdir()
                (nro_dir / 'nro0.nro').write_bytes(b'nro0-v1')
                (nro_dir / 'nro.tsv').write_text('# header\nnro0\tsha\t7\tmod\n')
                dst4, key4 = regress.modules_for(tree, g, True, 1)
                self.assertNotEqual(key4, key3)
                self.assertEqual((dst4 / 'nro0.patched.bin').read_bytes(), b'patched:nro0-v1')
                self.assertTrue((dst4 / 'nro.tsv').is_file())

                # Missing nro.tsv in cache forces a rewrite even with .done present.
                (dst4 / 'nro.tsv').unlink()
                before = spawn.call_count
                regress.modules_for(tree, g, True, 1)
                self.assertEqual(spawn.call_count, before + 3)
                self.assertTrue((dst4 / 'nro.tsv').is_file())

                # Updating NRO bytes or profile rows read by patch_nso.py changes the cache key.
                (nro_dir / 'nro0.nro').write_bytes(b'nro0-v2')
                dst5, key5 = regress.modules_for(tree, g, True, 1)
                self.assertNotEqual(key5, key4)
                self.assertEqual((dst5 / 'nro0.patched.bin').read_bytes(), b'patched:nro0-v2')

                (prof / 'game.tsv').write_text('build\tv0\t1.0\tmain=bbb\n')
                _, key6 = regress.modules_for(tree, g, True, 1)
                self.assertNotEqual(key6, key5)

            # A rewriter exiting 0 without writing all products must fail without publishing .done.
            (exefs / 'main').write_bytes(b'main-v3')
            def incomplete_rewrite(cmd, **kw):
                out, mod = Path(cmd[3]), cmd[4]
                (out / f'{mod}.patched.bin').write_bytes(b'only-bin')
                return NS(p=NS(poll=lambda: 0, returncode=0), finish=lambda: 0, stragglers=[])
            with patch.object(regress, 'rewriter_key', return_value='rev1'), patch.object(regress, 'say'), \
                 patch.object(regress.proc_group, 'Group', side_effect=incomplete_rewrite), patch.object(regress.time, 'sleep'):
                with self.assertRaisesRegex(regress.HarnessError, 'main.fixups.tsv'):
                    regress.modules_for(tree, g, True, 1)

    def test_modules_for_without_rewrite_tracks_build_bytes_and_rewriter_tracks_nso_syms(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); patched = root / 'patched_v0'; patched.mkdir()
            (patched / 'main.patched.bin').write_bytes(b'build-a')
            g = NS(patched=patched)
            path1, key1 = regress.modules_for(None, g, False, 1)
            self.assertEqual(path1, patched)
            self.assertEqual(regress.modules_for(None, g, False, 1), (patched, key1))
            (patched / 'main.patched.bin').write_bytes(b'build-b')
            path2, key2 = regress.modules_for(None, g, False, 1)
            self.assertEqual(path2, patched)
            self.assertNotEqual(key2, key1)

            tree = NS(path=root)
            for rel in (str(p.relative_to(REPO)) for p in regress.tool_inputs.rewriter_tool_files(REPO)):
                dst = root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((REPO / rel).read_bytes())
            rev1 = regress.rewriter_key(tree)
            for rel in ('dm/tools/nso_syms.py', 'dm/tools/exefs_patch.py', 'dm/tools/decomp.py', 'dm/tools/native_c.py',
                        'dm/tools/patches/__init__.py', 'dm/tools/patches/common.py', 'dm/tools/patches/engine_misc.py'):
                p = root / rel; old = p.read_bytes()
                p.write_bytes(old + b'\n')
                self.assertNotEqual(regress.rewriter_key(tree), rev1, rel)
                p.write_bytes(old)
                self.assertEqual(regress.rewriter_key(tree), rev1, rel)
            # A new module under dm/tools/patches/ (and any transitive dm/tools import it adds) invalidates rewriter_key; an unrelated tool does not.
            extra = root / 'dm/tools/patches/synthetic_mod.py'
            helper = root / 'dm/tools/synthetic_helper.py'
            helper.write_bytes(b'VAL = 1\n')
            self.assertEqual(regress.rewriter_key(tree), rev1)
            extra.write_bytes(b'import synthetic_helper\n')
            rev2 = regress.rewriter_key(tree)
            self.assertNotEqual(rev2, rev1)
            helper.write_bytes(b'VAL = 2\n')
            self.assertNotEqual(regress.rewriter_key(tree), rev2)
            extra.unlink(); helper.unlink()
            self.assertEqual(regress.rewriter_key(tree), rev1)

    def test_modules_for_strips_ambient_exefs_patches(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); exefs = root / 'extract/v0/ExeFS'; exefs.mkdir(parents=True)
            (exefs / 'main').write_bytes(b'main-nso')
            (root / 'dm/games/0100000000000000').mkdir(parents=True)
            (root / 'dm/games/0100000000000000/game.tsv').write_text('build\tmain\tdeadbeef\n')
            g = NS(id='0100000000000000', folder=root, build=root, ver='v0', patched=root / 'patched_v0', derived=False,
                   env=lambda t: {'DM_GAME': '0100000000000000', 'DM_EXEFS_PATCHES': str(root / 'ambient-mods')})
            tree = NS(id='rev', path=root, py=lambda *a: 'main\n')
            seen_env = {}
            def fake_run(items, jobs, cmd_fn, log_fn, env, tool):
                seen_env.update(env)
                dst = Path(cmd_fn('main')[3])
                for ext in ('patched.bin', 'fixups.tsv', 'gates.tsv'): (dst / f'main.{ext}').write_bytes(b'ok')
            with patch.object(regress, 'rewriter_key', return_value='rev1'), patch.object(regress, 'say'), \
                 patch.object(regress.proc_group, 'run_parallel', side_effect=fake_run):
                regress.modules_for(tree, g, True, 1)
            self.assertNotIn('DM_EXEFS_PATCHES', seen_env)

    def test_vk_build_records_failure_even_without_generated_shaders(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); tool = root / 'dm/gfx/tools/vk_shaders.py'; tool.parent.mkdir(parents=True)
            tool.write_text('raise SystemExit(1)\n')
            g = NS(id='game', folder=root, build=root, kind='vk', env=lambda tree: dict(regress.os.environ), shader_roots=list)
            with patch.object(regress, 'chain_key', return_value=('version', 'inputs', 'key')):
                manifest, _ = regress.chain_build(NS(id='tree', path=root), g, NS(tools_fp='', jobs=1, pause_lock=None))
            self.assertTrue(manifest['build_failed'])
            self.assertEqual(manifest['shaders'], {})

    def test_vk_failure_without_msl_fails_the_check(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            root = Path(td)
            tree = NS(id='tree'); g = NS(id='game', name='game')
            a = NS(baseline='base', candidate='cand', no_smoke=True, rewrite=False, quick=False)
            stack.enter_context(patch.object(regress, 'Tree', return_value=tree))
            stack.enter_context(patch.object(regress, 'rewriter_key', return_value='same'))
            baseline = {'kind': 'vk', 'shaders': {'key': {'st': 'ok'}}, 'failed': 0}
            candidate = {'kind': 'vk', 'shaders': {}, 'failed': 0, 'build_failed': True}
            stack.enter_context(patch.object(regress, 'chain_build', side_effect=[(baseline, root), (candidate, root)]))
            stack.enter_context(patch.object(regress, 'new_report', return_value={'games': {}}))
            finish = stack.enter_context(patch.object(regress, 'finish', return_value=1))
            stack.enter_context(patch.object(regress, 'say'))
            regress.cmd_check(a, [g])
            self.assertEqual(finish.call_args.args[0]['games']['game']['status'], 'NEW-FAIL')

    def test_vk_manifest_matches_multi_entry_and_single_entry_reflections(self):
        import hashlib
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); msl = root / 'msl'; msl.mkdir(); table = root / 'vk_shaders.tsv'; log = root / 'build.log'
            single = '1111222233334444'
            mod, name = 'aaaabbbbccccdddd', '9999888877776666'
            vert_key, frag_key = f'{mod}_0_{name}', f'{mod}_4_{name}'
            vp_key = f'{vert_key}_vp1'
            for k, body in ((single, 'vertex void s() {}'), (vert_key, 'vertex void v() {}'),
                            (vp_key, 'vertex void v_vp() {}'), (frag_key, 'fragment void f() {}')):
                (msl / f'{k}.metal').write_text(body)
            row_single = f'{single}\tvert\tu:0.0=0\t/single.spv'
            row_vert = f'{mod}\tvert\tu:0.0=0\t/multi.spv\t{name}\t{vert_key}'
            row_frag = f'{mod}\tfrag\tt:0.1=0\t/multi.spv\t{name}\t{frag_key}'
            table.write_text('\n'.join(['# header\twith\ttabs', row_single, row_vert, row_frag]) + '\n')

            base = regress.vk_manifest(msl, table, True, log)
            digest = lambda ln: hashlib.sha256(ln.encode()).hexdigest()[:16]
            self.assertEqual(base[single]['refl'], digest(row_single))
            self.assertEqual(base[vert_key]['refl'], digest(row_vert))
            self.assertEqual(base[frag_key]['refl'], digest(row_frag))
            self.assertNotEqual(base[vert_key]['refl'], base[frag_key]['refl'])
            self.assertNotIn('refl', base[vp_key])

            row_frag_changed = f'{mod}\tfrag\tt:0.1=1\t/multi.spv\t{name}\t{frag_key}'
            table.write_text('\n'.join(['# header', row_single, row_vert, row_frag_changed]) + '\n')
            cand = regress.vk_manifest(msl, table, True, log)
            diff = regress.chain_diff({'shaders': base}, {'shaders': cand})
            self.assertEqual(diff['changed'], {'msl': 0, 'reflection': 1, 'variants': 0, 'shaders': 1, 'keys': [frag_key]})

    def test_reused_vk_manifest_of_older_hashes_refreshes_reflections_once(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); g = NS(id='game', kind='vk', folder=root)
            out = regress.game_root(g) / 'chain/key'
            msl = out / 'msl'; vk = out / 'vk'; msl.mkdir(parents=True); vk.mkdir(parents=True)
            single, mod, name = '1111222233334444', 'aaaabbbbccccdddd', '9999888877776666'
            vert_key, frag_key = f'{mod}_0_{name}', f'{mod}_4_{name}'
            for k in (single, vert_key, frag_key):
                (msl / f'{k}.metal').write_text(f'// {k}\n')
            table = vk / 'vk_shaders.tsv'
            table.write_text('\n'.join([
                f'{single}\tvert\tu:0.0=0\t/single.spv',
                f'{mod}\tvert\tu:0.0=0\t/multi.spv\t{name}\t{vert_key}',
                f'{mod}\tfrag\tt:0.1=0\t/multi.spv\t{name}\t{frag_key}',
            ]) + '\n')
            fresh = regress.vk_manifest(msl, table, True, out / 'build.log')
            stale_shaders = {k: {fk: fv for fk, fv in v.items() if k == single or fk != 'refl'} for k, v in fresh.items()}
            (out / 'manifest.json').write_text(json.dumps({'kind': 'vk', 'shaders': stale_shaders}))

            with patch.object(regress, 'ROOT', root), patch.object(regress, 'chain_key', return_value=('v', 'i', 'key')), \
                 patch.object(regress, 'vk_reflections', wraps=regress.vk_reflections) as refresh:
                manifest, _ = regress.chain_build(NS(path=root), g, NS(tools_fp='', jobs=1))
                self.assertEqual((manifest['shaders'], manifest['hashes']), (fresh, regress.VK_HASHES))
                saved = json.loads((out / 'manifest.json').read_text())
                self.assertEqual(saved['hashes'], regress.VK_HASHES)
                self.assertNotIn('secs', saved)
                self.assertEqual(saved['shaders'], fresh)
                regress.chain_build(NS(path=root), g, NS(tools_fp='', jobs=1))
            refresh.assert_called_once()


class InterfaceCheck(unittest.TestCase):
    def test_each_tree_uses_its_own_pso_offline_and_imports(self):   # baseline and candidate trees each run pso_offline in their own process (PR #3190 / #3176: new dmsh_abi constant)
        import sys
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            out = root / 'out'; lib = out / 'b-testchain'; lib.mkdir(parents=True)
            vs, ps = '0' * 16, '1' * 16
            (lib / f'{vs}_b.json').write_text(json.dumps({'chain': 'testchain', 'entry': 'main0'}))
            (lib / f'{vs}_b.metal').write_text(VS)
            (lib / f'{ps}_b.json').write_text(json.dumps({'chain': 'testchain', 'entry': 'main0'}))
            (lib / f'{ps}_b.metal').write_text(PS)
            prof = root / 'prof'; prof.mkdir()
            (prof / 'shader_pairs.tsv').write_text(f'{vs}\t{ps}\n')

            trees = {}
            for name, has_new_const, include_in_plan in (('base', False, False), ('cand', True, True)):
                t = root / name
                tools = t / 'dm/gfx/tools'; tools.mkdir(parents=True)
                dm_tools = t / 'dm/tools'; dm_tools.mkdir(parents=True)
                games = t / 'dm/games'; games.mkdir(parents=True)
                (games / 'game.py').write_text('print("gl")\n')
                (dm_tools / 'romfs.py').write_text(f'TREE = {name!r}\n')   # romfs is already in the harness process's sys.modules
                (tools / 'dmsh_abi.py').write_text('BORDER_FC = 216\n' + ('BLEND_OFF_FC = 217\n' if has_new_const else ''))
                (tools / 'lazy_helper.py').write_text(f'INCLUDE = {include_in_plan!r}\n')
                (tools / 'pso_offline.py').write_text(
                    'import os, sys\n'
                    'from pathlib import Path\n'
                    'sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))\n'
                    'import romfs\n'
                    f'assert romfs.TREE == {name!r}, romfs.TREE\n'
                    'import dmsh_abi as abi\n'
                    + ('_ = abi.BLEND_OFF_FC\n' if has_new_const else '_ = abi.BORDER_FC\n') +
                    'def pair_text(paths): return b"".join(Path(p).read_bytes() for p in paths if p and Path(p).is_file())\n'
                    'def read_pairs(text): return [tuple(l.split("\\t")[:2]) for l in text.decode().splitlines() if l and "\\t" in l]\n'
                    'def plan(lib_dir, chain, pairs, zero):\n'
                    '    import lazy_helper\n'
                    '    bases = [(f"{vk}_b", "main0", f"{fk}_b", "main0") for vk, fk in pairs] if lazy_helper.INCLUDE else []\n'
                    '    return bases, [], {}\n'
                )
                tr = regress.Tree.__new__(regress.Tree); tr.id, tr.path = name, t
                trees[name] = tr

            g = NS(id='0100000000000000', build=root / 'build',
                   profile_dir=lambda tree: prof, env=lambda tree: dict(os.environ))
            path0 = list(sys.path)
            # Discovery can already have imported dmsh_abi for another test.
            missing = object()
            modules = {name: sys.modules.get(name, missing) for name in ('pso_offline', 'dmsh_abi', 'lazy_helper')}
            self.assertIn('romfs', sys.modules)
            for order in (('base', 'cand'), ('cand', 'base')):
                res = {name: regress.interface_check(trees[name], g, out) for name in order}
                self.assertEqual(res['base'], {'checked': 1, 'bad': [], 'not_in_archive': 1})
                self.assertEqual(res['cand']['checked'], 1)
                self.assertEqual(res['cand']['not_in_archive'], 0)
                self.assertEqual(res['cand']['bad'], [{'vs': vs, 'entry': 'main0', 'ps': ps, 'missing': ['locn1'], 'type': ['locn2 float4/int4']}])
            self.assertEqual(sys.path, path0)
            for name, original in modules.items():
                self.assertIs(sys.modules.get(name, missing), original, name)


class Validated(unittest.TestCase):
    """--record: dm/games/<id>/validated.tsv, the chain a game was last green on"""
    def run_record(self, td, status, record=True, dirty=False, mode='quick', smoke=True, chain='aaaa11112222', runs=None, command='check', derived=False):
        games = Path(td) / 'dm/games'; (games / 'g1').mkdir(parents=True, exist_ok=True)
        head = Path(td) / 'dm/gfx/nvn'; head.mkdir(parents=True, exist_ok=True)
        (head / 'dmsh_chain.h').write_text(f'#define DMSH_CHAIN "{chain}"\n')
        route = {'reach': (120, 5), 'shots': [4]}
        green = {'exit': None, 'max_frame': 180, 'reached': True, 'secs': 6, 'shots': {'4': {'dhash': '0123456789abcdef', 'rgb16': '00' * 768}}}
        label = 'candidate' if command == 'check' else 'baseline'
        gr = {'status': status, **({'smoke': {'route': route, label: [green] if runs is None else runs}} if smoke else {})}
        rep = {'command': command, 'mode': mode, 'machine': {'model': 'Mac14,6', 'macos': '26.1'}, 'games': {'g1': gr}}
        tree = NS(commit='0123456789abcdef', dirty=dirty, path=Path(td))
        with patch.object(regress, 'REPO', Path(td)), patch.object(regress, 'say'):
            regress.record_validated(NS(record=record), rep, tree, [NS(id='g1', derived=derived)])
        return games / 'g1/validated.tsv'

    def test_green_writes_the_file(self):
        for status in ('PASS', 'CHANGED'):
            with self.subTest(status), tempfile.TemporaryDirectory() as td:
                f = self.run_record(td, status)
                self.assertTrue(f.read_text().startswith('# '))
                row = regress.read_validated(f)['quick']
                self.assertEqual((row['chain'], row['commit'], row['machine'], row['macos']), ('aaaa11112222', '0123456789', 'Mac14,6', '26.1'))
                self.assertRegex(row['date'], r'^\d{4}-\d\d-\d\d$')

    def test_modes_keep_one_row_each(self):
        with tempfile.TemporaryDirectory() as td:
            self.run_record(td, 'PASS', mode='quick', chain='aaaa11112222')
            f = self.run_record(td, 'PASS', mode='full', chain='bbbb33334444')
            self.run_record(td, 'PASS', mode='quick', chain='cccc55556666')
            rows = regress.read_validated(f)
            self.assertEqual((rows['quick']['chain'], rows['full']['chain']), ('cccc55556666', 'bbbb33334444'))
            self.assertEqual(sum(1 for x in f.read_text().splitlines() if not x.startswith('#')), 2)

    def test_red_leaves_the_record(self):
        for status in ('NEW-FAIL', 'REGRESSION', 'ERROR'):
            with self.subTest(status), tempfile.TemporaryDirectory() as td:
                f = self.run_record(td, 'PASS'); before = f.read_text()
                self.run_record(td, status, chain='bbbb33334444')
                self.assertEqual(f.read_text(), before)

    def test_without_record_no_file(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(self.run_record(td, 'PASS', record=False).exists())

    def test_no_boot_run_no_file(self):   # a chain-only result says nothing about the game's boot
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(self.run_record(td, 'PASS', smoke=False).exists())
            self.assertFalse(self.run_record(td, 'PASS', mode='static').exists())

    def test_known_boot_failure_keeps_last_green(self):
        route = {'reach': (120, 5), 'shots': [4]}
        green = {'exit': None, 'max_frame': 180, 'reached': True, 'secs': 6, 'shots': {'4': {'dhash': '0123456789abcdef', 'rgb16': '00' * 768}}}
        for failure in ({'crash': {'signal': 'SIGSEGV'}}, {'exit': 1}, {'hang_at_s': 3}, {'max_frame': -1},
                        {'reached': False}, {'prebuild': {'exit': 1}}, {'shots': {}},
                        {'pipeline': {'depth_profile': 'gl', 'depth_runtime': ['zero']}}, {'pipeline': {'stamp_mismatch': True}}):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as td:
                failed = green | failure
                levels, known, _ = regress.smoke_diff([failed], [failed], route)
                self.assertFalse(any(levels.values()))   # unchanged broken boots are PASS in a regression check
                self.assertTrue(known)
                f = self.run_record(td, 'PASS'); before = f.read_text()
                self.run_record(td, 'PASS', chain='bbbb33334444', runs=[failed])
                self.assertEqual(f.read_text(), before)

    def test_empty_or_partially_failed_runs_do_not_record(self):
        for runs in ([], [{'max_frame': 1}, {'max_frame': -1}]):
            with self.subTest(runs=runs), tempfile.TemporaryDirectory() as td:
                self.assertFalse(self.run_record(td, 'PASS', runs=runs).exists())

    def test_baseline_success_can_record(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertTrue(self.run_record(td, 'PASS', command='baseline').is_file())

    def test_derived_profile_does_not_validate_repository_profile(self):
        with tempfile.TemporaryDirectory() as td:
            f = self.run_record(td, 'PASS'); before = f.read_text()
            self.run_record(td, 'PASS', chain='bbbb33334444', derived=True)
            self.assertEqual(f.read_text(), before)

    def test_record_error_keeps_completed_report(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            root = Path(td)
            self.run_record(td, 'PASS')
            tree = NS(id='tree', path=root, commit='0123456789abcdef', dirty=False,
                      describe=lambda: {'rev': 'test', 'sha': '0123456789abcdef'})
            route = {'reach': None, 'shots': []}
            game = NS(id='g1', name='game', folder=root / 'nsp', derived=False, route=lambda: route)
            manifest = {'key': 'key', 'kind': 'nvn', 'failed': 0, 'total': 1, 'ok': 1}
            a = NS(rev='test', no_smoke=False, quick=True, rewrite=False, runs=1, record=True, out=str(root / 'report'))
            stack.enter_context(patch.object(regress, 'REPO', root))
            stack.enter_context(patch.object(regress, 'Tree', return_value=tree))
            stack.enter_context(patch.object(regress, 'artifacts', return_value={'manifest': manifest}))
            stack.enter_context(patch.object(regress, 'smoke_series', return_value=[{'exit': None, 'max_frame': 180}]))
            stack.enter_context(patch.object(regress, 'smoke_context', return_value={}))
            stack.enter_context(patch.object(regress, 'machine', return_value={'model': 'test', 'chip': 'test', 'macos': 'test', 'xcode': 'test'}))
            stack.enter_context(patch.object(regress, 'say'))
            write_text = Path.write_text
            def fail_record(path, text, *args, **kwargs):
                if path.name == 'validated.tsv': raise PermissionError('read-only profile')
                return write_text(path, text, *args, **kwargs)
            stack.enter_context(patch.object(Path, 'write_text', fail_record))
            with self.assertRaisesRegex(regress.HarnessError, 'regression report was saved'):
                regress.cmd_baseline(a, [game])
            self.assertEqual(json.loads((root / 'report/report.json').read_text())['status'], 'PASS')
            self.assertIn('game `g1`: PASS', (root / 'report/report.md').read_text())

    def test_validation_metadata_does_not_change_profile_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prof = root / 'dm/games/g1'; prof.mkdir(parents=True)
            (prof / 'game.tsv').write_text('name\tgame\n')
            g = NS(id='g1', folder=root / 'nsp', derived=False)
            first = regress.Game.profile_dir(g, NS(path=root))
            (prof / 'validated.tsv').write_text('quick\tchain=old\n')
            self.assertEqual(regress.Game.profile_dir(g, NS(path=root)), first)
            self.assertFalse((first / 'validated.tsv').exists())

    def test_dirty_tree(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(regress.read_validated(self.run_record(td, 'PASS', dirty=True))['quick']['commit'], '0123456789+dirty')

    def test_list_shows_current_and_old(self):
        with tempfile.TemporaryDirectory() as td:
            self.run_record(td, 'PASS', chain='aaaa11112222')
            with patch.object(regress, 'REPO', Path(td)):
                self.assertIn('quick chain aaaa11112222 (current)', regress.validated_text('g1'))
                self.assertEqual(regress.validated_text('nobody'), 'never recorded')
                (Path(td) / 'dm/gfx/nvn/dmsh_chain.h').write_text('#define DMSH_CHAIN "dddd77778888"\n')
                self.assertIn('(old, now dddd77778888)', regress.validated_text('g1'))
                g = NS(id='g1', name='n', kind='nvn', ver='1', folder=Path(td), route=lambda: None)
                with patch.object(regress, 'find_games', return_value=[g]), patch.object(regress, 'say') as say:
                    regress.cmd_list(NS())
                self.assertIn('green: quick chain aaaa11112222 (old', say.call_args.args[0])

    def test_profiles_validated_files_read(self):
        for f in (REPO / 'dm/games').glob('*/validated.tsv'):
            for mode, row in regress.read_validated(f).items():
                self.assertIn(mode, ('quick', 'full'), f)
                self.assertTrue(row.get('chain') and row.get('commit') and row.get('date'), f)


class HostAndGL(unittest.TestCase):
    def _make_host_tree(self, root, codec_val, legacy=False):
        hd = root / 'dm/host'; hd.mkdir(parents=True)
        codec_dir = root / 'dm/third_party/codec'; codec_dir.mkdir(parents=True)
        (codec_dir / 'codec.c').write_text(f'#define CODEC_VAL "{codec_val}"\n')
        (hd / 'main.c').write_text('#include <stdio.h>\n#include "../third_party/codec/codec.c"\nint main(void) { printf("%s:%s\\n", CODEC_VAL, GAME_ID); return 0; }\n')
        if legacy:
            makefile = textwrap.dedent('''\
                .PHONY: FORCE dmhost
                FORCE:
                dmhost: main.c FORCE
                \t@sleep 0.15
                \t@cc -DGAME_ID='"$(GAME)"' main.c -o $@
            ''')
        else:
            makefile = textwrap.dedent('''\
                HOST_BIN = gen/$(GAME)/dmhost
                OBJ_DIR = gen/$(GAME)/obj
                HOST_OBJ = $(OBJ_DIR)/main.c.o
                $(OBJ_DIR)/%.c.o: %.c
                \t@mkdir -p $(dir $@)
                \tcc -MMD -MP -DGAME_ID='"$(GAME)"' -c $< -o $@
                $(HOST_BIN): $(HOST_OBJ)
                \t@mkdir -p $(dir $@)
                \tcc -o $@ $<
                dmhost: $(HOST_BIN)
                \t@cmp -s $(HOST_BIN) $@ || cp $(HOST_BIN) $@
                -include $(HOST_OBJ:.o=.d)
            ''')
        (hd / 'Makefile').write_text(makefile)

    def test_host_for_tracks_included_codec_across_revisions_and_reuses_identical_output(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            t1, t2 = root / 'tree1', root / 'tree2'
            self._make_host_tree(t1, 'v1')
            self._make_host_tree(t2, 'v2')
            g = NS(id='010015100B514000', env=lambda tree: dict(os.environ, DM_GAME='010015100B514000'))
            with patch.object(regress, 'game_root', return_value=root / 'regress'), patch.object(regress, 'say'):
                dst1, k1, _ = regress.host_for(NS(path=t1, id='r1'), g, 1)
                dst2, k2, _ = regress.host_for(NS(path=t2, id='r2'), g, 1)
                self.assertNotEqual((dst1, k1), (dst2, k2))
                self.assertEqual(subprocess.check_output([str(dst1)], text=True).strip(), 'v1:010015100B514000')
                self.assertEqual(subprocess.check_output([str(dst2)], text=True).strip(), 'v2:010015100B514000')
                dst1_again, k1_again, s1_again = regress.host_for(NS(path=t1, id='r1'), g, 1)
                self.assertEqual((dst1_again, k1_again, s1_again), (dst1, k1, 0))
                past = time.time() - 5
                for p in t1.rglob('*'):
                    if p.is_file(): os.utime(p, (past, past))
                (t1 / 'dm/third_party/codec/codec.c').write_text('#define CODEC_VAL "v1_updated"\n')
                dst1_new, k1_new, _ = regress.host_for(NS(path=t1, id='r1'), g, 1)
                self.assertNotEqual((dst1_new, k1_new), (dst1, k1))
                self.assertEqual(subprocess.check_output([str(dst1_new)], text=True).strip(), 'v1_updated:010015100B514000')

    def test_host_for_isolates_concurrent_titles_on_per_title_and_legacy_makefiles(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as td:
                root = Path(td); tree = root / 'tree'
                self._make_host_tree(tree, 'shared', legacy=legacy)
                games = [NS(id=gid, env=lambda t, gid=gid: dict(os.environ, DM_GAME=gid)) for gid in ('010015100B514000', '0100535012974000')]
                with patch.object(regress, 'game_root', side_effect=lambda g, root=root: root / 'regress' / g.id), patch.object(regress, 'say'):
                    with cf.ThreadPoolExecutor(max_workers=2) as pool:
                        futs = [pool.submit(regress.host_for, NS(path=tree, id='rev'), g, 1) for g in games]
                        results = {g.id: fut.result()[0] for g, fut in zip(games, futs)}
                for gid, exe in results.items():
                    self.assertEqual(subprocess.check_output([str(exe)], text=True).strip(), f'shared:{gid}')

    def test_gl_fixed_function_chain_key_manifest_and_translation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            p = root / 'translations.json'; p.write_text('{}')
            self.assertEqual(regress.gl_manifest(p, True, root / 'log', fixed=True), {})
            with self.assertRaises(regress.HarnessError): regress.gl_manifest(p, False, root / 'log', fixed=True)
            with self.assertRaises(regress.HarnessError): regress.gl_manifest(p, True, root / 'log', fixed=False)
            (root / 'translations_nonempty.json').write_text(json.dumps({'a_frag': {'st': 'ok'}}))
            with self.assertRaises(regress.HarnessError): regress.gl_manifest(root / 'translations_nonempty.json', True, root / 'log', fixed=True)

            # gl_fixed_mode uses profile_guess.build_sources evidence, not title ID
            build = root / '0100000000000001_build'
            (build / 'extract/v1/ExeFS').mkdir(parents=True)
            (build / 'extract/v1/ExeFS/main').write_bytes(b'main')
            (build / 'extract/v1/RomFS').mkdir(parents=True)
            g = NS(id='0100000000000001', kind='gl', build=build, ver='v1',
                   romfs=lambda: build / 'extract/v1/RomFS',
                   shader_roots=lambda: [build / 'extract/v1/RomFS'],
                   env=lambda tree: dict(os.environ, DM_GAME='0100000000000001'))
            with patch.object(regress, 'load_module', return_value=NS(build_sources=lambda e, r, m: {'gl_fixed': (True, 'fixed')})):
                self.assertTrue(regress.gl_fixed_mode(g))
            with patch.object(regress, 'load_module', side_effect=lambda name, path: NS(build_sources=lambda e, r, m: {'gl_fixed': (False, 'shader')})):
                self.assertFalse(regress.gl_fixed_mode(g))

            # chain_key distinguishes fixed-function from shader-based GL
            tree_root = root / 'repo'; tree_root.mkdir()
            (tree_root / 'dm').symlink_to(REPO / 'dm')
            tools_bin = root / 'bin'; tools_bin.mkdir()
            xcrun = tools_bin / 'xcrun'
            xcrun.write_text(f'#!{sys.executable}\n' + textwrap.dedent('''\
                import pathlib, sys
                args = sys.argv[1:]
                if '-o' in args: pathlib.Path(args[args.index('-o') + 1]).write_bytes(b'stub-metal')
            '''))
            xcrun.chmod(0o755)
            tree = NS(path=tree_root, id='cand')
            fake_env = dict(os.environ, PATH=str(tools_bin) + os.pathsep + os.environ['PATH'])
            with patch.dict(os.environ, fake_env, clear=True):
                with patch.object(regress, 'gl_fixed_mode', return_value=True):
                    _, _, k_fixed = regress.chain_key(tree, g, 'tools')
                with patch.object(regress, 'gl_fixed_mode', return_value=False):
                    _, _, k_shader = regress.chain_key(tree, g, 'tools')
                self.assertNotEqual(k_fixed, k_shader)

                # End-to-end chain_build_locked with real gl_shaders.py and fake xcrun: fixed=True succeeds, fixed=False fails on empty sources
                (root / 'regress').mkdir(parents=True, exist_ok=True)
                with patch.object(regress, 'game_root', return_value=root / 'regress'), patch.object(regress, 'say'):
                    with patch.object(regress, 'gl_fixed_mode', return_value=True):
                        m, out = regress.chain_build_locked(tree, g, NS(jobs=1, pause_lock=None), 'v', 'v1', k_fixed, root / 'out_fixed')
                    self.assertEqual((m['total'], m['failed'], m['build_failed']), (0, 0, False))
                    self.assertTrue((out / 'gl/gl_shaders.metallib').is_file())
                    self.assertIn('# Fixed-function OpenGL uses the host Metal shaders', (out / 'gl/gl_shaders.tsv').read_text())
                    with patch.object(regress, 'gl_fixed_mode', return_value=False):
                        with self.assertRaises(regress.HarnessError):
                            regress.chain_build_locked(tree, g, NS(jobs=1, pause_lock=None), 'v', 'v1', k_shader, root / 'out_shader')

    def test_mixed_nvn_gl_chain_key_tracks_gl_capture_and_translator_without_changing_pure_nvn(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); build = root / ('0' * 16 + '_build')
            (build / 'patched_v0').mkdir(parents=True)
            pkg = build / 'shader/pkg'; pkg.mkdir(parents=True)
            (pkg / 'a.bin').write_bytes(b'nvn-shader')
            cap = build / 'extract/v0/gl_capture'; cap.mkdir(parents=True)
            vert = cap / '0123456789abcdef.vert'
            vert.write_text('#version 300 es\nvoid main() { gl_Position = vec4(0.0); }\n')
            prof = root / 'profile'; prof.mkdir()
            tools = root / 'tree/dm/gfx/tools'; tools.mkdir(parents=True)
            gl_reader = textwrap.dedent('''\
                import os
                def sources(roots):
                    for r in roots:
                        for d, _, fs in os.walk(r):
                            for fn in sorted(fs):
                                if fn.endswith('.vert'):
                                    yield open(os.path.join(d, fn), 'rb').read(), 'vert', '/' + fn
            ''')
            gl_tool = tools / 'gl_shaders.py'; gl_tool.write_text(gl_reader + '# v1\n')
            compiler = root / 'glslangValidator'; compiler.write_bytes(b'glslang-v1')

            g = regress.Game(root, build)
            g.id, g.kind, g.derived = '0100D2D0190A4000', 'nvn', False
            tree_path = root / 'tree'
            def tree_py(code, env=None, stdin=None):
                if 'dmsh_chain' in code: return '["chain", "inputs"]'
                return regress.Tree.py(NS(id='tree', path=tree_path), code, env, stdin)
            tree = NS(id='tree', path=tree_path, py=tree_py)
            with patch.object(g, 'profile_dir', return_value=prof), \
                 patch.dict(os.environ, {}, clear=True), \
                 patch.object(regress.shutil, 'which', return_value=str(compiler)):
                pure_before = regress.chain_key(tree, g, 'tools')[2]
                vert.write_text('#version 300 es\nvoid main() { gl_Position = vec4(1.0); }\n')
                self.assertEqual(regress.chain_key(tree, g, 'tools')[2], pure_before)
                (prof / 'gl_capture.tsv').write_text('# comment only\n\n')
                self.assertEqual(regress.chain_key(tree, g, 'tools')[2], pure_before)

                (prof / 'gl_capture.tsv').write_text('# GL stages\n0123456789abcdef.vert\n')
                mixed_base = regress.chain_key(tree, g, 'tools')[2]
                self.assertNotEqual(mixed_base, pure_before)

                # A GL-only edit invalidates the mixed key while NVN stays untouched.
                vert.write_text('#version 300 es\nvoid main() { gl_Position = vec4(2.0); }\n')
                mixed_gl_edit = regress.chain_key(tree, g, 'tools')[2]
                self.assertNotEqual(mixed_gl_edit, mixed_base)

                # Translator and compiler changes invalidate the mixed key.
                gl_tool.write_text(gl_reader + '# v2\n')
                mixed_tool_edit = regress.chain_key(tree, g, 'tools')[2]
                self.assertNotEqual(mixed_tool_edit, mixed_gl_edit)
                compiler.write_bytes(b'glslang-v2')
                self.assertNotEqual(regress.chain_key(tree, g, 'tools')[2], mixed_tool_edit)

                # Missing gl_capture directory when gl_capture.tsv lists stages fails explicitly.
                shutil.rmtree(cap)
                with self.assertRaises(regress.HarnessError):
                    regress.chain_key(tree, g, 'tools')

    def test_mixed_nvn_gl_build_writes_gl_beside_nvn_and_reports_failures(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td); build = root / 'build'; tree = root / 'tree'
            tools = tree / 'dm/gfx/tools'; tools.mkdir(parents=True)
            (tree / 'dm/tools').mkdir(parents=True)
            (tree / 'dm/tools/shader_lib.py').touch()
            (build / 'shader/pkg').mkdir(parents=True)
            cap = build / 'extract/v0/gl_capture'; cap.mkdir(parents=True)
            (cap / 'aaaabbbbccccdddd.vert').write_text('#version 300 es\nvoid main() {}\n')
            prof = root / 'profile'; prof.mkdir()
            (prof / 'game.tsv').write_text('name\tMixed\n')

            (tools / 'dmsh_build.py').write_text(textwrap.dedent('''\
                import json, sys
                from pathlib import Path
                out = Path(sys.argv[2]) / 'b-v'
                out.mkdir(parents=True, exist_ok=True)
                (out / '_b_build.json').write_text(json.dumps([{'key': '0123456789abcdef', 'st': 'ok', 'err': ''}]))
                (out / '0123456789abcdef_b.metal').write_text('kernel void main0() {}')
                (out / '0123456789abcdef_b.metallib').write_bytes(b'nvn-lib')
                (out / '0123456789abcdef_b.json').write_text('{}')
            '''))
            (tools / 'gl_shaders.py').write_text(textwrap.dedent('''\
                import os, sys
                from pathlib import Path
                def one(item, tmp):
                    mode = os.environ.get('TEST_GL_MODE', 'ok')
                    if mode == 'fail_stage':
                        return [('aaaabbbbccccdddd', None, ['vert: unsupported builtin'], None, '/aaaabbbbccccdddd.vert')]
                    msl = Path(tmp) / 'aaaabbbbccccdddd_v.metal'
                    msl.write_text('vertex void gl_aaaabbbbccccdddd_v() {}')
                    rows = [('aaaabbbbccccdddd', 'vert', ['r:-1:0'], str(msl), '/aaaabbbbccccdddd.vert')]
                    if mode == 'partial_fail':
                        rows.append(('1111222233334444', None, ['frag: sampler limit'], None, '/1111222233334444.frag'))
                    return rows
                def main():
                    import tempfile
                    mode = os.environ.get('TEST_GL_MODE', 'ok')
                    out = Path(sys.argv[-1])
                    with tempfile.TemporaryDirectory() as tmp:
                        one((b'src', 'vert', '/aaaabbbbccccdddd.vert'), tmp)
                    if mode in ('fail_lib', 'fail_stage'):
                        sys.exit(1)
                    gl_dir = out / 'gl'; gl_dir.mkdir(parents=True, exist_ok=True)
                    (gl_dir / 'gl_shaders.metallib').write_bytes(b'gl-lib')
                    (gl_dir / 'gl_shaders.tsv').write_text('# GL shader ABI 3\\naaaabbbbccccdddd\\tvert\\tr:-1:0\\t/aaaabbbbccccdddd.vert\\n')
            '''))

            g = NS(id='0100D2D0190A4000', name='Mixed', kind='nvn', folder=root, build=build, ver='v0',
                   env=lambda t: dict(os.environ), profile_dir=lambda t: prof)
            regress.game_root(g).mkdir(parents=True, exist_ok=True)
            a = NS(jobs=1, tools_fp='', pause_lock=None, shader_cache_gb=None)
            def run(cmd, log, cwd, env, args, what):
                r = regress.sh(cmd, cwd=cwd, env=env); log.write_text(r.stdout + r.stderr); return r.returncode, 0

            with patch.object(regress, 'interface_check', return_value={'checked': 0, 'bad': []}), \
                 patch.object(regress, 'run_heavy', side_effect=run), patch.object(regress, 'say'):
                # Pure NVN (no gl_capture.tsv): existing behavior unchanged, no gl/ directory or build_failed flag.
                pure_out = root / 'out_pure'
                pure_m, _ = regress.chain_build_locked(NS(path=tree, id='pure'), g, a, 'v', 'i', 'k-pure', pure_out)
                self.assertEqual((pure_m['total'], pure_m['ok'], pure_m['failed']), (1, 1, 0))
                self.assertNotIn('build_failed', pure_m)
                self.assertFalse((pure_out / 'gl').exists())

                # Mixed NVN+GL: gl/ built beside b-v.img and GL stages included in manifest.
                (prof / 'gl_capture.tsv').write_text('aaaabbbbccccdddd.vert\n')
                mixed_out = root / 'out_ok'
                with patch.dict(os.environ, TEST_GL_MODE='ok'):
                    ok_m, _ = regress.chain_build_locked(NS(path=tree, id='base'), g, a, 'v', 'i', 'k-ok', mixed_out)
                self.assertEqual((ok_m['total'], ok_m['ok'], ok_m['failed'], ok_m['build_failed']), (2, 2, 0, False))
                self.assertIn('0123456789abcdef', ok_m['shaders'])
                self.assertIn('gl:aaaabbbbccccdddd_vert', ok_m['shaders'])
                self.assertTrue((mixed_out / 'gl/gl_shaders.metallib').is_file())
                self.assertTrue((mixed_out / 'gl/gl_shaders.tsv').is_file())

                # Re-hashing an older NVN manifest version preserves supplemental GL entries.
                stale = json.loads((mixed_out / 'manifest.json').read_text())
                stale['hashes'] = regress.NVN_HASHES - 1
                (mixed_out / 'manifest.json').write_text(json.dumps(stale))
                rehashed, _ = regress.chain_build_locked(NS(path=tree, id='base'), g, a, 'v', 'i', 'k-ok', mixed_out)
                self.assertIn('gl:aaaabbbbccccdddd_vert', rehashed['shaders'])
                self.assertIn('0123456789abcdef', rehashed['shaders'])

                # Supplemental GL translation failure is visible in manifest, cmd_check, and report_md.
                fail_out = root / 'out_fail'
                with patch.dict(os.environ, TEST_GL_MODE='fail_stage'):
                    fail_m, _ = regress.chain_build_locked(NS(path=tree, id='cand'), g, a, 'v', 'i', 'k-fail', fail_out)
                self.assertEqual((fail_m['total'], fail_m['ok'], fail_m['failed'], fail_m['build_failed']), (2, 1, 1, True))
                self.assertEqual(fail_m['shaders']['gl:aaaabbbbccccdddd_vert']['st'], 'translation failed')
                self.assertIn('unsupported builtin', fail_m['shaders']['gl:aaaabbbbccccdddd_vert']['err'])

                # Partial GL translation failure (exit 0, library still built) is still visible in manifest.
                partial_out = root / 'out_partial'
                with patch.dict(os.environ, TEST_GL_MODE='partial_fail'):
                    partial_m, _ = regress.chain_build_locked(NS(path=tree, id='partial'), g, a, 'v', 'i', 'k-partial', partial_out)
                self.assertEqual((partial_m['total'], partial_m['ok'], partial_m['failed'], partial_m['build_failed']), (3, 2, 1, False))
                self.assertEqual(partial_m['shaders']['gl:1111222233334444_vert']['st'], 'translation failed')

                # Supplemental GL library build failure is reported as a GL failure, not NVN.
                lib_fail_out = root / 'out_lib_fail'
                with patch.dict(os.environ, TEST_GL_MODE='fail_lib'):
                    lib_fail_m, _ = regress.chain_build_locked(NS(path=tree, id='cand2'), g, a, 'v', 'i', 'k-libfail', lib_fail_out)
                self.assertTrue(lib_fail_m['build_failed'])
                self.assertEqual(lib_fail_m['shaders']['gl:aaaabbbbccccdddd_vert']['st'], 'library failed')

            with ExitStack() as stack:
                ca = NS(baseline='base', candidate='cand', no_smoke=True, rewrite=False, quick=False)
                stack.enter_context(patch.object(regress, 'Tree', return_value=NS(id='tree')))
                stack.enter_context(patch.object(regress, 'rewriter_key', return_value='same'))
                stack.enter_context(patch.object(regress, 'chain_build', side_effect=[(ok_m, mixed_out), (fail_m, fail_out)]))
                stack.enter_context(patch.object(regress, 'new_report', return_value={'games': {}}))
                finish = stack.enter_context(patch.object(regress, 'finish', return_value=1))
                stack.enter_context(patch.object(regress, 'say'))
                regress.cmd_check(ca, [g])
                gr = finish.call_args.args[0]['games'][g.id]
                self.assertEqual(gr['status'], 'NEW-FAIL')
                self.assertTrue(any('GL shader build failed' in r for r in gr['reasons']), gr['reasons'])
                self.assertEqual([x['key'] for x in gr['chain']['newly_failing']], ['gl:aaaabbbbccccdddd_vert'])
                md = regress.report_md({'baseline': None, 'candidate': None, 'command': 'chain', 'mode': 'static', 'status': 'NEW-FAIL', 'machine': {'chip': 'x', 'macos': 'x', 'xcode': 'x'}, 'secs': 1, 'games': {g.id: {'secs': {}, **gr}}})
                self.assertIn('`gl:aaaabbbbccccdddd_vert`', md)

    def _init_disposable_repo(self, td):
        repo = Path(td) / 'repo'; root = Path(td) / 'root'
        repo.mkdir(); root.mkdir()
        def g(*args):
            subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True, text=True)
        g('init')
        g('config', 'user.name', 'test')
        g('config', 'user.email', 'test@example.com')
        # A developer's global core.excludesFile (one that ignores *.bin, say) hides the untracked payloads the
        # Tree tests copy, and the copy then never runs; the disposable repo ignores only what it says it does.
        (Path(td) / 'no-excludes').touch()
        g('config', 'core.excludesFile', str(Path(td) / 'no-excludes'))
        (repo / 'tracked.txt').write_text('base\n')
        g('add', 'tracked.txt')
        g('commit', '-m', 'init')
        return repo, root

    def test_tree_interrupted_copy_legacy_overlay_and_clean_reuse(self):
        with tempfile.TemporaryDirectory() as td:
            repo, root = self._init_disposable_repo(td)
            u1, u2 = b'first untracked payload\n' * 32, b'second untracked payload\n' * 64
            (repo / 'extra').mkdir()
            (repo / 'extra/a.bin').write_bytes(u1)
            (repo / 'extra/b.bin').write_bytes(u2)
            real_copy2 = shutil.copy2
            copied = []
            def fail_second(src, dst, *a, **kw):
                copied.append(Path(src).name)
                if len(copied) == 2:
                    Path(dst).write_bytes(u2[:5])
                    raise RuntimeError('interrupted second copy')
                return real_copy2(src, dst, *a, **kw)
            with patch.object(regress, 'REPO', repo), patch.object(regress, 'ROOT', root):
                with patch.object(regress.shutil, 'copy2', side_effect=fail_second), self.assertRaisesRegex(RuntimeError, 'interrupted second copy'):
                    regress.Tree('worktree')
                # Retry publishes both untracked files intact and stamps completion marker.
                t = regress.Tree('worktree')
                self.assertEqual((t.path / 'extra/a.bin').read_bytes(), u1)
                self.assertEqual((t.path / 'extra/b.bin').read_bytes(), u2)
                marker = root / 'trees' / f'{t.id}.ready'
                self.assertTrue(marker.is_file())
                # Completed snapshot is reused without recopying.
                with patch.object(regress.shutil, 'copy2', side_effect=AssertionError('should not recopy')):
                    t_reuse = regress.Tree('worktree')
                self.assertEqual(t_reuse.id, t.id)
                self.assertEqual(t_reuse.path, t.path)
                # Unmarked legacy overlay with a truncated file is repaired on first reuse and marked ready.
                marker.unlink()
                (t.path / 'extra/b.bin').write_bytes(u2[:7])
                t_repaired = regress.Tree('worktree')
                self.assertEqual(t_repaired.id, t.id)
                self.assertEqual((t_repaired.path / 'extra/a.bin').read_bytes(), u1)
                self.assertEqual((t_repaired.path / 'extra/b.bin').read_bytes(), u2)
                self.assertTrue(marker.is_file())
                # Clean revision preserves <sha12> ID and unmarked clean cache reuse.
                head_sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
                clean = regress.Tree('HEAD')
                self.assertEqual(clean.id, head_sha[:12])
                self.assertFalse((root / 'trees' / f'{clean.id}.ready').exists())
                with patch.object(regress, 'git', wraps=regress.git) as wrapped_git:
                    clean2 = regress.Tree('HEAD')
                self.assertEqual(clean2.id, clean.id)
                self.assertFalse(any(call.args[:2] == ('worktree', 'add') for call in wrapped_git.call_args_list))

    def test_tree_concurrent_caller_waits_for_complete_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            repo, root = self._init_disposable_repo(td)
            u1, u2 = b'alpha-bytes\n' * 16, b'beta-bytes\n' * 48
            (repo / 'sub').mkdir()
            (repo / 'sub/one.bin').write_bytes(u1)
            (repo / 'sub/two.bin').write_bytes(u2)
            real_copy2 = shutil.copy2
            first_copied = threading.Event()
            release_second = threading.Event()
            copy_calls = []
            def gated_copy2(src, dst, *a, **kw):
                copy_calls.append(Path(src).name)
                if len(copy_calls) == 1:
                    res = real_copy2(src, dst, *a, **kw)
                    first_copied.set()
                    self.assertTrue(release_second.wait(timeout=10), 'writer was not released')
                    return res
                return real_copy2(src, dst, *a, **kw)
            results, errors = {}, []
            def run_tree(slot):
                try: results[slot] = regress.Tree('worktree')
                except BaseException as e: errors.append((slot, e))
            with patch.object(regress, 'REPO', repo), patch.object(regress, 'ROOT', root), patch.object(regress.shutil, 'copy2', side_effect=gated_copy2):
                writer = threading.Thread(target=run_tree, args=('writer',))
                writer.start()
                self.assertTrue(first_copied.wait(timeout=10), 'writer never copied first file')
                reader = threading.Thread(target=run_tree, args=('reader',))
                reader.start()
                # Reader must remain blocked while writer holds the snapshot lock mid-copy.
                reader.join(timeout=0.2)
                self.assertTrue(reader.is_alive(), 'concurrent caller returned before snapshot publication completed')
                release_second.set()
                writer.join(timeout=10); reader.join(timeout=10)
            self.assertEqual(errors, [])
            self.assertEqual(results['writer'].id, results['reader'].id)
            self.assertEqual(copy_calls, ['one.bin', 'two.bin'])   # reader reused the published snapshot without recopying
            for slot in ('writer', 'reader'):
                p = results[slot].path
                self.assertEqual((p / 'sub/one.bin').read_bytes(), u1)
                self.assertEqual((p / 'sub/two.bin').read_bytes(), u2)

    def test_gl_chain_key_uses_selected_revision_discovery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rom_a = root / 'rom_a'; rom_a.mkdir()
            rom_b = root / 'rom_b'; rom_b.mkdir()
            lib = rom_a / 'lib.glsl'; lib.write_text('float helper() { return 1.0; }\n')
            vert = rom_b / 'main.vert'; vert.write_text('#version 300 es\nvoid main() { gl_Position = vec4(0.0); }\n')

            def make_tree(name, include_helper):
                troot = root / name
                tools = troot / 'dm/gfx/tools'; tools.mkdir(parents=True)
                (troot / 'dm/mac').mkdir(parents=True)
                (troot / 'dm/mac/min_os.mk').write_text('MACOS_MIN := 15.0\n')
                (tools / 'local_filter.py').write_text(f'INCLUDE_HELPER = {include_helper!r}\n')
                (tools / 'gl_shaders.py').write_text(textwrap.dedent('''\
                    import os, local_filter
                    def sources(roots):
                        for r in roots:
                            for d, _, fs in os.walk(r):
                                for fn in sorted(fs):
                                    p = os.path.join(d, fn)
                                    data = open(p, 'rb').read()
                                    if fn.endswith('.vert'):
                                        yield data, 'vert', '/' + fn
                                    elif fn.endswith('.glsl') and (local_filter.INCLUDE_HELPER or b'void main' in data):
                                        yield data, None, '/' + fn
                '''))
                return NS(id=name, path=troot)

            tree_old = make_tree('rev_old', True)
            tree_new = make_tree('rev_new', False)
            g = NS(kind='gl', ver='v0', shader_roots=lambda: [rom_a, rom_b])

            with patch.dict(os.environ, {}, clear=True), patch.object(regress.shutil, 'which', return_value=None):
                k_old_1 = regress.chain_key(tree_old, g, 'tools')[2]
                k_new_1 = regress.chain_key(tree_new, g, 'tools')[2]
                self.assertEqual(k_old_1, regress.chain_key(tree_old, g, 'tools')[2])
                self.assertEqual(k_new_1, regress.chain_key(tree_new, g, 'tools')[2])

                # Order of roots does not change either revision's key.
                g_rev = NS(kind='gl', ver='v0', shader_roots=lambda: [rom_b, rom_a])
                self.assertEqual(k_old_1, regress.chain_key(tree_old, g_rev, 'tools')[2])
                self.assertEqual(k_new_1, regress.chain_key(tree_new, g_rev, 'tools')[2])

                # Editing helper-only lib.glsl invalidates only the revision whose reader includes it.
                lib.write_text('float helper() { return 2.0; }\n')
                k_old_2 = regress.chain_key(tree_old, g, 'tools')[2]
                k_new_2 = regress.chain_key(tree_new, g, 'tools')[2]
                self.assertNotEqual(k_old_2, k_old_1)
                self.assertEqual(k_new_2, k_new_1)

                # Reversing baseline and candidate order keeps per-revision isolation intact.
                lib.write_text('float helper() { return 1.0; }\n')
                self.assertEqual(regress.chain_key(tree_new, g, 'tools')[2], k_new_1)
                self.assertEqual(regress.chain_key(tree_old, g, 'tools')[2], k_old_1)

                # Editing a shared standalone shader invalidates both revisions.
                vert.write_text('#version 300 es\nvoid main() { gl_Position = vec4(1.0); }\n')
                self.assertNotEqual(regress.chain_key(tree_old, g, 'tools')[2], k_old_1)
                self.assertNotEqual(regress.chain_key(tree_new, g, 'tools')[2], k_new_1)

                # Supplemental NVN+GL capture discovery also uses the selected tree's reader.
                lib.write_text('float helper() { return 1.0; }\n')
                cap = root / 'nvn_build/extract/v0/gl_capture'; cap.mkdir(parents=True)
                cap_lib = cap / 'lib.glsl'; cap_lib.write_text('float cap_helper() { return 1.0; }\n')
                nvn_pkg = root / 'nvn_build/shader/pkg'; nvn_pkg.mkdir(parents=True)
                (nvn_pkg / 'a.bin').write_bytes(b'nvn')
                prof = root / 'prof'; prof.mkdir()
                (prof / 'gl_capture.tsv').write_text('lib.glsl\n')
                nvn_g = NS(id='0100D2D0190A4000', kind='nvn', build=root / 'nvn_build', ver='v0',
                           profile_dir=lambda t: prof, env=lambda t: {})
                def wrap_nvn(t):
                    def py(code, env=None, stdin=None):
                        if 'dmsh_chain' in code: return '["chain", "inputs"]'
                        return regress.Tree.py(t, code, env, stdin)
                    return NS(id=t.id, path=t.path, py=py)
                nvn_old, nvn_new = wrap_nvn(tree_old), wrap_nvn(tree_new)
                m_old_1 = regress.chain_key(nvn_old, nvn_g, 'tools')[2]
                m_new_1 = regress.chain_key(nvn_new, nvn_g, 'tools')[2]
                cap_lib.write_text('float cap_helper() { return 2.0; }\n')
                self.assertNotEqual(regress.chain_key(nvn_old, nvn_g, 'tools')[2], m_old_1)
                self.assertEqual(regress.chain_key(nvn_new, nvn_g, 'tools')[2], m_new_1)

    def test_vk_chain_key_uses_selected_revision_discovery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            build = root / 'build'
            dir_a = build / 'a'; dir_a.mkdir(parents=True)
            dir_b = build / 'b'; dir_b.mkdir(parents=True)
            spv = dir_a / 'base.spv'; spv.write_bytes(b'\x03\x02\x23\x07base-v1')
            alt = dir_b / 'extra.alt'; alt.write_bytes(b'ALT-v1')

            def make_tree(name, include_alt):
                troot = root / name
                tools = troot / 'dm/gfx/tools'; tools.mkdir(parents=True)
                (troot / 'dm/mac').mkdir(parents=True)
                (troot / 'dm/mac/min_os.mk').write_text('MACOS_MIN := 15.0\n')
                (tools / 'vk_filter.py').write_text(f'INCLUDE_ALT = {include_alt!r}\n')
                (tools / 'vk_shaders.py').write_text(textwrap.dedent('''\
                    import os, vk_filter
                    def spirv_files(root):
                        for d, _, fs in os.walk(root):
                            for fn in sorted(fs):
                                if fn.endswith('.spv') or (vk_filter.INCLUDE_ALT and fn.endswith('.alt')):
                                    yield os.path.join(d, fn)
                '''))
                return NS(id=name, path=troot)

            tree_all = make_tree('vk_all', True)
            tree_spv = make_tree('vk_spv', False)
            g = NS(kind='vk', ver='v0', build=build, env=lambda t: {}, shader_roots=lambda: [dir_a, dir_b])

            with patch.dict(os.environ, {}, clear=True):
                k_all_1 = regress.chain_key(tree_all, g, 'tools')[2]
                k_spv_1 = regress.chain_key(tree_spv, g, 'tools')[2]
                self.assertEqual(k_all_1, regress.chain_key(tree_all, g, 'tools')[2])
                self.assertEqual(k_spv_1, regress.chain_key(tree_spv, g, 'tools')[2])

                # Root order does not affect the key.
                g_rev = NS(kind='vk', ver='v0', build=build, env=lambda t: {}, shader_roots=lambda: [dir_b, dir_a])
                self.assertEqual(k_all_1, regress.chain_key(tree_all, g_rev, 'tools')[2])
                self.assertEqual(k_spv_1, regress.chain_key(tree_spv, g_rev, 'tools')[2])

                # Editing extra.alt invalidates only the revision that selects .alt files.
                alt.write_bytes(b'ALT-v2')
                self.assertNotEqual(regress.chain_key(tree_all, g, 'tools')[2], k_all_1)
                self.assertEqual(regress.chain_key(tree_spv, g, 'tools')[2], k_spv_1)

                # Reversing tree order preserves identical keys.
                alt.write_bytes(b'ALT-v1')
                self.assertEqual(regress.chain_key(tree_spv, g, 'tools')[2], k_spv_1)
                self.assertEqual(regress.chain_key(tree_all, g, 'tools')[2], k_all_1)

                # Editing base.spv invalidates both revisions.
                spv.write_bytes(b'\x03\x02\x23\x07base-v2')
                self.assertNotEqual(regress.chain_key(tree_all, g, 'tools')[2], k_all_1)
                self.assertNotEqual(regress.chain_key(tree_spv, g, 'tools')[2], k_spv_1)

    def test_gl_fixed_mode_uses_selected_revision_profile_guess(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            build = root / '0100000000000001_build'
            (build / 'extract/v1/ExeFS').mkdir(parents=True)
            (build / 'extract/v1/ExeFS/main').write_bytes(b'main')
            (build / 'extract/v1/RomFS').mkdir(parents=True)
            g = NS(id='0100000000000001', kind='gl', build=build, ver='v1',
                   romfs=lambda: build / 'extract/v1/RomFS',
                   shader_roots=lambda: [build / 'extract/v1/RomFS'])

            def make_tree(name, pg_body):
                troot = root / name
                (troot / 'dm/games').mkdir(parents=True)
                (troot / 'dm/gfx/tools').mkdir(parents=True)
                (troot / 'dm/mac').mkdir(parents=True)
                (troot / 'dm/mac/min_os.mk').write_text('MACOS_MIN := 15.0\n')
                (troot / 'dm/games/profile_guess.py').write_text(pg_body)
                (troot / 'dm/gfx/tools/gl_shaders.py').write_text('def sources(roots): return []\n')
                return NS(id=name, path=troot)

            t_fixed = make_tree('rev_fixed', "def build_sources(e, r, m): return {'gl_fixed': (True, 'fixed')}\n")
            t_shader = make_tree('rev_shader', "def build_sources(e, r, m): return {'gl_fixed': (False, 'shader')}\n")
            t_legacy = make_tree('rev_legacy', "def build_sources(e, r, m): return {}\n")

            self.assertTrue(regress.gl_fixed_mode(g, t_fixed))
            self.assertFalse(regress.gl_fixed_mode(g, t_shader))
            self.assertFalse(regress.gl_fixed_mode(g, t_legacy))
            with patch.dict(os.environ, {}, clear=True), patch.object(regress.shutil, 'which', return_value=None):
                self.assertNotEqual(regress.chain_key(t_fixed, g, 'tools')[2], regress.chain_key(t_shader, g, 'tools')[2])

    def test_selected_revision_discovery_errors_explicitly_and_uses_tree_py(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            broken = NS(id='rev_broken', path=root / 'empty')
            broken.path.mkdir()
            gl_g = NS(kind='gl', ver='v0', shader_roots=lambda: [root])
            vk_g = NS(kind='vk', ver='v0', build=root, env=lambda t: {}, shader_roots=lambda: [root])

            with patch.dict(os.environ, {}, clear=True), patch.object(regress.shutil, 'which', return_value=None):
                with self.assertRaisesRegex(regress.HarnessError, 'rev_broken.*GL shader discovery'):
                    regress.chain_key(broken, gl_g, 'tools')
                with self.assertRaisesRegex(regress.HarnessError, 'rev_broken.*Vulkan shader discovery'):
                    regress.chain_key(broken, vk_g, 'tools')

            # Uses tree.py when provided and strips PYTHONPATH so REPO imports cannot leak.
            seen = []
            def fake_py(code, env=None, stdin=None):
                seen.append((code, env, stdin))
                return 'a' * 64
            tree = NS(id='rev_py', path=root, py=fake_py)
            with patch.dict(os.environ, {'PYTHONPATH': str(REPO / 'dm/gfx/tools')}, clear=False):
                self.assertEqual(regress.gl_sources_digest(tree, [root]), 'a' * 64)
            self.assertEqual(len(seen), 1)
            self.assertNotIn('PYTHONPATH', seen[0][1])
            self.assertEqual(json.loads(seen[0][2]), [str(root)])


class ShaderExtractionReuse(unittest.TestCase):
    """Shared shader extraction dependency tracking, output validation, and untested reporting."""
    GID = '0100123456789000'

    def _minimal_nso(self, path, bid=b'\x11' * 16):
        import struct
        hdr = bytearray(0x100)
        hdr[0:4] = b'NSO0'
        hdr[0x40:0x50] = bid
        # Single empty uncompressed text segment at 0x100
        struct.pack_into('<3I', hdr, 0x10, 0x100, 0, 0)
        struct.pack_into('<3I', hdr, 0x20, 0x100, 0, 0)
        struct.pack_into('<3I', hdr, 0x30, 0x100, 0, 0)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes(hdr))

    def _synthetic_compute_nvn(self, shared_bytes=16):
        import struct
        code = bytearray(b'\x79\x56\x34\x12' + bytes(0xfc)) + bytes.fromhex('0f00000000000000') * 8
        ctl = bytearray(0x880)
        ctl[:4] = b'\x34\x12\x76\x98'
        struct.pack_into('<I', ctl, 0x20, len(ctl))
        struct.pack_into('<I', ctl, 0x704, len(code))
        struct.pack_into('<3I', ctl, 0x748, 8, 8, 1)
        struct.pack_into('<I', ctl, 0x754, shared_bytes)
        co = 0x10
        ko = co + len(ctl)
        return struct.pack('<4I', len(ctl), co, len(code), ko) + bytes(ctl) + bytes(code)

    def _make_fake_split_tree(self, root, name, marker, *, extra_game_tsv='', manual_facts=None):
        t = root / name
        prof = t / 'dm/games' / self.GID
        prof.mkdir(parents=True)
        (prof / 'game.tsv').write_text(
            'name\tSynthetic NVN\nmodules\tmain\nshader_groups\t/=romfs\nshader_note\tSynthetic\n' + extra_game_tsv
        )
        if manual_facts is not None:
            (prof / 'shader_facts_manual.tsv').write_text(manual_facts)
        (t / 'dm/games/game.py').write_bytes((REPO / 'dm/games/game.py').read_bytes())
        tools = t / 'dm/gfx/tools'
        tools.mkdir(parents=True)
        (tools / 'reader_mod.py').write_text(f'TAG = {marker!r}\n')
        (tools / 'shader_split.py').write_text(textwrap.dedent('''\
            import os, sys
            from pathlib import Path
            from reader_mod import TAG
            args = sys.argv[1:]
            if args and args[0] == '--json-paths': args = args[1:]
            if args and args[0] == '--sibling-roms': args = args[2:]
            pkg, mapout, factsout, pairsout, psoout = map(Path, args[2:7])
            pkg.mkdir(parents=True, exist_ok=True)
            (pkg / 'cs_romfs.bin').write_bytes(f'PKG:{TAG}'.encode())
            manual = ''
            gdir = os.environ.get('DM_GAMES_DIR', '').split(os.pathsep)[0]
            mp = Path(gdir) / os.environ['DM_GAME'] / 'shader_facts_manual.tsv' if gdir else None
            if mp and mp.is_file(): manual = mp.read_text().strip()
            mapout.write_text(f'cs_romfs.bin\\t0\\tcompute\\t0000000000000001\\t/{TAG}\\n')
            factsout.write_text(f'0000000000000001\\t{{"tag":"{TAG}","manual":"{manual}"}}\\n')
            pairsout.write_text('# pairs\\n')
            psoout.write_text('# pso\\n')
            pairsout.with_name('geo_pairs.tsv').write_text('# geo\\n')
            print('shaders: 1 (compute 1)')
        '''))
        return NS(path=t, id=name)

    def _pack_build_with_packer(self, nsp_mod, repo_tree, build, *, write_tables=True, derived=False, mods=(), glslc_play=()):
        prof_src = repo_tree.path / 'dm/games' / self.GID
        own = build / 'profile' / self.GID
        own.mkdir(parents=True, exist_ok=True)
        header = (f'# Derived from game profile {self.GID} by scripts/build_ipa_from_nsp.py for v0 (1.0)\n'
                  if derived else f'# Derived shader tables from game profile {self.GID}; registered module builds and settings are preserved.\n')
        (own / 'game.tsv').write_text(header + (prof_src / 'game.tsv').read_text())
        if (prof_src / 'shader_facts_manual.tsv').is_file():
            shutil.copyfile(prof_src / 'shader_facts_manual.tsv', own / 'shader_facts_manual.tsv')
        if derived:
            (build / 'profile' / f'{self.GID}.derived.key').write_text('derived\n')
        (build / 'patched_v0').mkdir(parents=True, exist_ok=True)
        (build / 'tools').mkdir(parents=True, exist_ok=True)
        (build / 'tools/dmhost').write_bytes(b'host')
        romfs = build / 'extract/v0/RomFS'
        romfs.mkdir(parents=True, exist_ok=True)
        (romfs / 'data.bin').write_bytes(b'romfs-bytes')
        main = build / 'extract/v0/ExeFS/main'
        self._minimal_nso(main)
        logs = build / 'logs'; logs.mkdir(parents=True, exist_ok=True)
        pkg = build / 'shader/pkg'
        g = regress.gamemod.Game(own)
        env = dict(os.environ, DM_GAME=self.GID, DM_GAMES_DIR=str(own.parent), DM_GAMES_FIRST='1')
        with patch.object(nsp_mod, 'PROG', NS(stage=lambda *a, **k: None, set=lambda *a, **k: None, end=lambda *a, **k: None, say=lambda *a, **k: None)), \
             patch.object(nsp_mod, 'say'):
            nsp_mod.split_shaders(
                sys.executable, repo_tree.path, [romfs], [main], pkg, env, logs, g,
                provisional=derived, write_tables=write_tables, mods=mods, glslc_play=glslc_play,
            )

    def test_imported_reader_change_regenerates_even_when_build_tables_exist(self):
        nsp_mod = regress.load_module('test_nsp_shared', REPO / 'scripts/build_ipa_from_nsp.py')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / f'Synth [{self.GID}]'
            build = folder / f'{self.GID}_build'
            rev_a = self._make_fake_split_tree(root, 'rev_a', 'A')
            rev_b = self._make_fake_split_tree(root, 'rev_b', 'B')
            self._pack_build_with_packer(nsp_mod, rev_a, build)

            self.assertTrue((build / 'profile' / self.GID / 'shader_map.tsv').is_file())
            self.assertTrue(regress.tool_inputs.split_meta_path(build / 'shader/pkg').is_file())

            with patch.object(regress, 'REPO', rev_a.path), patch.object(regress, 'say'):
                g = regress.Game(folder, build)
                self.assertFalse(g.derived)
                # Baseline matching the packed build reuses build/shader/pkg and build/profile without running shader_split.py.
                with patch.object(regress, 'sh', side_effect=AssertionError('reused split must not run shader_split.py')):
                    prof_a = g.profile_dir(rev_a)
                    pkg_a = g.pkg_dir(rev_a)
                self.assertEqual((g.extraction_state(rev_a) or {}).get('status'), 'reused')
                self.assertEqual(pkg_a, build / 'shader/pkg')
                self.assertIn('/A', (prof_a / 'shader_map.tsv').read_text())

                # Candidate modifying imported reader A -> B regenerates instead of reusing build tables.
                prof_b = g.profile_dir(rev_b)
                self.assertEqual((g.extraction_state(rev_b) or {}).get('status'), 'regenerated')
                self.assertFalse((g.extraction_state(rev_b) or {}).get('cached'))
                pkg_b = g.pkg_dir(rev_b)
                self.assertTrue((g.extraction_state(rev_b) or {}).get('cached'))
                self.assertNotEqual(prof_a, prof_b)
                self.assertNotEqual(pkg_a, pkg_b)
                self.assertIn('/B', (prof_b / 'shader_map.tsv').read_text())
                self.assertEqual((pkg_b / 'cs_romfs.bin').read_bytes(), b'PKG:B')

                # Second lookup for rev_b hits the validated regress/split cache without re-running shader_split.py.
                with patch.object(regress, 'sh', side_effect=AssertionError('cached split must not re-run')):
                    self.assertEqual(g.profile_dir(rev_b), prof_b)
                self.assertTrue((g.extraction_state(rev_b) or {}).get('cached'))

                # Tampering with a generated table in build/profile invalidates rev_a reuse via pkg.outputs.key.
                (build / 'profile' / self.GID / 'shader_facts.tsv').write_text('0000000000000001\t{"tampered":true}\n')
                prof_a_repaired = g.profile_dir(rev_a)
                self.assertEqual((g.extraction_state(rev_a) or {}).get('status'), 'regenerated')
                self.assertIn('"tag":"A"', (prof_a_repaired / 'shader_facts.tsv').read_text())

    def test_manual_facts_and_derived_builds_respect_extraction_inputs(self):
        nsp_mod = regress.load_module('test_nsp_shared_2', REPO / 'scripts/build_ipa_from_nsp.py')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Editing shader_facts_manual.tsv in candidate invalidates build table reuse.
            folder = root / f'Manual [{self.GID}]'
            build = folder / f'{self.GID}_build'
            rev_1 = self._make_fake_split_tree(root, 'm1', 'A', manual_facts='k\t1\n')
            rev_2 = self._make_fake_split_tree(root, 'm2', 'A', manual_facts='k\t2\n')
            self._pack_build_with_packer(nsp_mod, rev_1, build)
            with patch.object(regress, 'REPO', rev_1.path), patch.object(regress, 'say'):
                g = regress.Game(folder, build)
                p1 = g.profile_dir(rev_1)
                p2 = g.profile_dir(rev_2)
                self.assertEqual((g.extraction_state(rev_1) or {}).get('status'), 'reused')
                self.assertEqual((g.extraction_state(rev_2) or {}).get('status'), 'regenerated')
                self.assertNotEqual(p1, p2)
                self.assertIn('k\t1', (p1 / 'shader_facts.tsv').read_text())
                self.assertIn('k\t2', (p2 / 'shader_facts.tsv').read_text())

            # 2. Derived/provisional build (g.derived=True) still checks revision reader changes.
            dfolder = root / f'Derived [{self.GID}]'
            dbuild = dfolder / f'{self.GID}_build'
            rev_a = self._make_fake_split_tree(root, 'da', 'A')
            rev_b = self._make_fake_split_tree(root, 'db', 'B')
            self._pack_build_with_packer(nsp_mod, rev_a, dbuild, derived=True)
            with patch.object(regress, 'REPO', rev_a.path), patch.object(regress, 'say'):
                dg = regress.Game(dfolder, dbuild)
                self.assertTrue(dg.derived)
                pa = dg.profile_dir(rev_a)
                pb = dg.profile_dir(rev_b)
                self.assertEqual((dg.extraction_state(rev_a) or {}).get('status'), 'reused')
                self.assertEqual((dg.extraction_state(rev_b) or {}).get('status'), 'regenerated')
                self.assertIn('/A', (pa / 'shader_map.tsv').read_text())
                self.assertIn('/B', (pb / 'shader_map.tsv').read_text())

    def test_real_shader_split_compute_shared_memory_produces_distinct_chain_keys(self):
        nsp_mod = regress.load_module('test_nsp_real_split', REPO / 'scripts/build_ipa_from_nsp.py')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / f'RealSplit [{self.GID}]'
            build = folder / f'{self.GID}_build'

            def make_real_tree(name, shared_override=None):
                t = root / name
                (t / 'dm').mkdir(parents=True)
                for sub in ('tools', 'ios', 'mac', 'third_party'):
                    if (REPO / 'dm' / sub).exists():
                        (t / 'dm' / sub).symlink_to(REPO / 'dm' / sub)
                (t / 'dm/games').mkdir(parents=True)
                for p in (REPO / 'dm/games').iterdir():
                    if p.is_file():
                        (t / 'dm/games' / p.name).symlink_to(p)
                prof = t / 'dm/games' / self.GID
                prof.mkdir(parents=True)
                (prof / 'game.tsv').write_text('name\tReal Split\nmodules\tmain\nshader_groups\t/=romfs\nshader_note\tReal Split\n')
                (t / 'dm/gfx').mkdir(parents=True)
                for p in (REPO / 'dm/gfx').iterdir():
                    if p.name != 'tools':
                        (t / 'dm/gfx' / p.name).symlink_to(p)
                tools = t / 'dm/gfx/tools'
                tools.mkdir()
                for p in (REPO / 'dm/gfx/tools').iterdir():
                    if p.name != 'split':
                        (tools / p.name).symlink_to(p)
                split_dst = tools / 'split'
                shutil.copytree(REPO / 'dm/gfx/tools/split', split_dst)
                if shared_override is not None:
                    rec_path = split_dst / 'records.py'
                    src = rec_path.read_text(encoding='utf-8')
                    old_expr = "(sh + 15) // 16 * 16"
                    self.assertIn(old_expr, src)
                    rec_path.write_text(src.replace(old_expr, str(shared_override), 1), encoding='utf-8')
                tr = regress.Tree.__new__(regress.Tree)
                tr.path, tr.id = t, name
                return tr

            rev_16 = make_real_tree('rev_16')
            rev_32 = make_real_tree('rev_32', shared_override=32)

            # Pack initial build using rev_16 and real shader_split.py.
            own = build / 'profile' / self.GID
            own.mkdir(parents=True)
            (own / 'game.tsv').write_text(
                f'# Derived shader tables from game profile {self.GID}; registered module builds and settings are preserved.\n'
                + (rev_16.path / 'dm/games' / self.GID / 'game.tsv').read_text()
            )
            (build / 'patched_v0').mkdir(parents=True)
            (build / 'tools').mkdir(parents=True)
            (build / 'tools/dmhost').write_bytes(b'host')
            romfs = build / 'extract/v0/RomFS'; romfs.mkdir(parents=True)
            (romfs / 'compute_cs.nvn').write_bytes(self._synthetic_compute_nvn(shared_bytes=16))
            main = build / 'extract/v0/ExeFS/main'
            self._minimal_nso(main)
            logs = build / 'logs'; logs.mkdir(parents=True)
            pkg = build / 'shader/pkg'
            env = dict(os.environ, DM_GAME=self.GID, DM_GAMES_DIR=str(own.parent), DM_GAMES_FIRST='1', J='1')
            with patch.dict(os.environ, J='1'), \
                 patch.object(nsp_mod, 'PROG', NS(stage=lambda *a, **k: None, set=lambda *a, **k: None, end=lambda *a, **k: None, say=lambda *a, **k: None)), \
                 patch.object(nsp_mod, 'say'):
                nsp_mod.split_shaders(sys.executable, rev_16.path, [romfs], [main], pkg, env, logs, regress.gamemod.Game(own), provisional=False, write_tables=True)

            self.assertIn('"shared":16', (own / 'shader_facts.tsv').read_text())

            with patch.dict(os.environ, J='1'), patch.object(regress, 'REPO', rev_16.path), patch.object(regress, 'say'):
                g = regress.Game(folder, build)
                prof_16 = g.profile_dir(rev_16)
                prof_32 = g.profile_dir(rev_32)
                self.assertEqual((g.extraction_state(rev_16) or {}).get('status'), 'reused')
                self.assertEqual((g.extraction_state(rev_32) or {}).get('status'), 'regenerated')
                self.assertIn('"shared":16', (prof_16 / 'shader_facts.tsv').read_text())
                self.assertIn('"shared":32', (prof_32 / 'shader_facts.tsv').read_text())
                _, inp_16, key_16 = regress.chain_key(rev_16, g, 'tools')
                _, inp_32, key_32 = regress.chain_key(rev_32, g, 'tools')
                self.assertNotEqual(inp_16, inp_32)
                self.assertNotEqual(key_16, key_32)

    def test_unreproducible_extraction_reports_untested_and_blocks_changed_revisions(self):
        nsp_mod = regress.load_module('test_nsp_untested', REPO / 'scripts/build_ipa_from_nsp.py')
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / f'NoExtract [{self.GID}]'
            build = folder / f'{self.GID}_build'
            rev_a = self._make_fake_split_tree(root, 'rev_a', 'A')
            rev_a2 = self._make_fake_split_tree(root, 'rev_a2', 'A')
            rev_b = self._make_fake_split_tree(root, 'rev_b', 'B')
            self._pack_build_with_packer(nsp_mod, rev_a, build)

            # Remove extract/ (as --no-keep-extracted does) so extraction cannot be reproduced.
            shutil.rmtree(build / 'extract')

            def run_check(base_tree, cand_tree, game_obj):
                a = NS(baseline='base', candidate='cand', no_smoke=True, rewrite=False, quick=False)
                manifest = {'kind': 'nvn', 'ok': 1, 'total': 1, 'failed': 0, 'shaders': {'0000000000000001': {'st': 'ok'}}}
                with ExitStack() as stack:
                    stack.enter_context(patch.object(regress, 'REPO', base_tree.path))
                    stack.enter_context(patch.object(regress, 'Tree', side_effect=[base_tree, cand_tree]))
                    stack.enter_context(patch.object(regress, 'rewriter_key', return_value='same'))
                    cb = stack.enter_context(patch.object(regress, 'chain_build', return_value=(manifest, root)))
                    stack.enter_context(patch.object(regress, 'new_report', return_value={
                        'command': 'chain', 'mode': 'static', 'status': 'PASS', 'baseline': None, 'candidate': None,
                        'machine': {'chip': 'x', 'macos': 'x', 'xcode': 'x'}, 'secs': 1, 'games': {},
                    }))
                    finish = stack.enter_context(patch.object(regress, 'finish', return_value=0))
                    stack.enter_context(patch.object(regress, 'say'))
                    regress.cmd_check(a, [game_obj])
                    rep = finish.call_args.args[0]
                    return rep['games'][game_obj.id], regress.report_md(rep), cb.call_count

            # 1. Extraction inputs unchanged between revisions: chain check proceeds, report explicitly flags extraction untested.
            with patch.object(regress, 'REPO', rev_a.path):
                g_same = regress.Game(folder, build)
            gr_same, md_same, calls_same = run_check(rev_a, rev_a2, g_same)
            self.assertEqual(gr_same['status'], 'PASS')
            self.assertEqual(calls_same, 2)
            self.assertEqual(gr_same['extraction']['status'], 'untested')
            self.assertFalse(gr_same['extraction']['changed'])
            self.assertIn('missing extracted ExeFS/main', gr_same['extraction']['reason'])
            self.assertIn('shader extraction untested', md_same)

            # 2. Extraction inputs changed between revisions (A -> B): refuses false PASS and marks ERROR + untested.
            with patch.object(regress, 'REPO', rev_a.path):
                g_diff = regress.Game(folder, build)
            gr_diff, md_diff, calls_diff = run_check(rev_a, rev_b, g_diff)
            self.assertEqual(gr_diff['status'], 'ERROR')
            self.assertEqual(calls_diff, 0)
            self.assertEqual(gr_diff['extraction']['status'], 'untested')
            self.assertTrue(gr_diff['extraction']['changed'])
            self.assertIn('shader extraction untested', md_diff)
            self.assertTrue(any('untested' in r for r in gr_diff['reasons']), gr_diff['reasons'])

            # 3. External --glslc-play build (recorded in pkg.split.json) is also reported as unreproducible/untested.
            play_folder = root / f'Play [{self.GID}]'
            play_build = play_folder / f'{self.GID}_build'
            cap_dir = root / 'ext_play'; cap_dir.mkdir()
            (cap_dir / ('a' * 16 + '.glslc')).write_bytes(b'glslc')
            self._pack_build_with_packer(nsp_mod, rev_a, play_build, glslc_play=[cap_dir])
            with patch.object(regress, 'REPO', rev_a.path):
                g_play = regress.Game(play_folder, play_build)
            gr_play, md_play, calls_play = run_check(rev_a, rev_b, g_play)
            self.assertEqual(gr_play['status'], 'ERROR')
            self.assertEqual(calls_play, 0)
            self.assertEqual(gr_play['extraction']['status'], 'untested')
            self.assertIn('--glslc-play', gr_play['extraction']['reason'])
            self.assertIn('shader extraction untested', md_play)

            # 4. Corrupted existing outputs with missing extract/ refuse fallback even when revisions are identical.
            (build / 'profile' / self.GID / 'shader_facts.tsv').write_text('corrupted\n')
            with patch.object(regress, 'REPO', rev_a.path):
                g_corrupt = regress.Game(folder, build)
            gr_corrupt, md_corrupt, calls_corrupt = run_check(rev_a, rev_a2, g_corrupt)
            self.assertEqual(gr_corrupt['status'], 'ERROR')
            self.assertEqual(calls_corrupt, 0)
            self.assertEqual(gr_corrupt['extraction']['status'], 'untested')
            self.assertIn('failed validation', gr_corrupt['extraction']['reason'])

    def test_empty_shader_splits_are_rejected_fresh_cached_and_fallback(self):
        nsp_mod = regress.load_module('test_nsp_empty_split', REPO / 'scripts/build_ipa_from_nsp.py')
        header_only = '# kind: evidence\npackage\tindex\tstage\tdm_ctl_sha16\tsource\n'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / f'EmptySplit [{self.GID}]'
            build = folder / f'{self.GID}_build'
            rev_ok = self._make_fake_split_tree(root, 'rev_ok', 'OK')
            rev_empty = self._make_fake_split_tree(root, 'rev_empty', 'EMPTY')
            (rev_empty.path / 'dm/gfx/tools/shader_split.py').write_text(textwrap.dedent('''\
                import sys
                from pathlib import Path
                args = sys.argv[1:]
                if args and args[0] == '--json-paths': args = args[1:]
                if args and args[0] == '--sibling-roms': args = args[2:]
                pkg, mapout, factsout, pairsout, psoout = map(Path, args[2:7])
                pkg.mkdir(parents=True, exist_ok=True)
                mapout.write_text('# kind: evidence\\npackage\\tindex\\tstage\\tdm_ctl_sha16\\tsource\\n')
                factsout.write_text('# facts\\n')
                pairsout.write_text('# pairs\\n')
                psoout.write_text('# pso\\n')
                pairsout.with_name('geo_pairs.tsv').write_text('# geo\\n')
                print('shaders: 0 ()')
            '''))
            self._pack_build_with_packer(nsp_mod, rev_ok, build)

            # 1. Fresh empty candidate split fails with ERROR, never calls chain_build, and publishes no split cache/partial dir.
            def run_check(base_tree, cand_tree, game_obj):
                a = NS(baseline='base', candidate='cand', no_smoke=True, rewrite=False, quick=False)
                manifest = {'kind': 'nvn', 'ok': 1, 'total': 1, 'failed': 0, 'shaders': {'0000000000000001': {'st': 'ok'}}}
                with ExitStack() as stack:
                    stack.enter_context(patch.object(regress, 'REPO', base_tree.path))
                    stack.enter_context(patch.object(regress, 'Tree', side_effect=[base_tree, cand_tree]))
                    stack.enter_context(patch.object(regress, 'rewriter_key', return_value='same'))
                    cb = stack.enter_context(patch.object(regress, 'chain_build', return_value=(manifest, root)))
                    stack.enter_context(patch.object(regress, 'new_report', return_value={
                        'command': 'chain', 'mode': 'static', 'status': 'PASS', 'baseline': None, 'candidate': None,
                        'machine': {'chip': 'x', 'macos': 'x', 'xcode': 'x'}, 'secs': 1, 'games': {},
                    }))
                    finish = stack.enter_context(patch.object(regress, 'finish', return_value=2))
                    stack.enter_context(patch.object(regress, 'say'))
                    regress.cmd_check(a, [game_obj])
                    return finish.call_args.args[0]['games'][game_obj.id], cb.call_count

            with patch.object(regress, 'REPO', rev_ok.path):
                g = regress.Game(folder, build)
            gr, calls = run_check(rev_ok, rev_empty, g)
            self.assertEqual(gr['status'], 'ERROR')
            self.assertEqual(calls, 0)
            self.assertTrue(any('found no shaders in main or the RomFS' in r for r in gr['reasons']), gr['reasons'])
            split_root = regress.game_root(g) / 'split'
            self.assertEqual([p.name for p in split_root.iterdir() if not p.name.endswith('.lock')], [])

            # 2. A stale cached empty split (with valid pkg.key and pkg.outputs.key from an older run) is rejected, not reused.
            prof_obj = regress.gamemod.Game(rev_empty.path / 'dm/games' / self.GID)
            plan = regress.tool_inputs.discover_build_split(build, prof_obj, ver=g.ver, patched=g.patched, derived=g.derived)
            inputs, _, _ = regress.tool_inputs.split_base_inputs(
                rev_empty.path, plan.roms, plan.mains, prof_obj,
                env=plan.env, provisional=plan.provisional, write_tables=plan.write_tables,
                allow_damaged=plan.allow_damaged, dlc_roms=plan.dlc_roms, oodle=plan.oodle, modules=plan.modules,
            )
            skey = regress.tool_inputs.split_input_key(inputs, prof_obj, write_tables=plan.write_tables)
            sdir = split_root / skey[:16]
            (sdir / 'pkg').mkdir(parents=True)
            (sdir / 'tables').mkdir(parents=True)
            (sdir / 'tables/shader_map.tsv').write_text(header_only)
            out_key = regress.tool_inputs.split_output_key(sdir / 'pkg', prof_obj, write_tables=True, tables_dir=sdir / 'tables')
            (sdir / 'pkg.outputs.key').write_text(f'{out_key}\n')
            (sdir / 'pkg.key').write_text(f'{skey}\nregenerated\n')
            self.assertEqual(regress.tool_inputs.split_cache_valid(
                sdir / 'pkg', prof_obj, skey, write_tables=True, tables_dir=sdir / 'tables',
                key_file=sdir / 'pkg.key', output_key_file=sdir / 'pkg.outputs.key', require_all_tables=False,
            ), (None, None))
            with patch.object(regress, 'REPO', rev_ok.path):
                g_cached = regress.Game(folder, build)
            gr_cached, calls_cached = run_check(rev_ok, rev_empty, g_cached)
            self.assertEqual(gr_cached['status'], 'ERROR')
            self.assertEqual(calls_cached, 0)
            self.assertTrue(any('found no shaders in main or the RomFS' in r for r in gr_cached['reasons']), gr_cached['reasons'])

            # 3. Unreproducible fallback rejects an existing build whose shader_map.tsv has only headers (even with valid pkg.outputs.key).
            shutil.rmtree(build / 'extract')
            own = build / 'profile' / self.GID
            (own / 'shader_map.tsv').write_text(header_only)
            own_out_key = regress.tool_inputs.split_output_key(build / 'shader/pkg', regress.gamemod.Game(own), write_tables=True, tables_dir=own)
            (build / 'shader/pkg.outputs.key').write_text(f'{own_out_key}\n')
            with patch.object(regress, 'REPO', rev_ok.path):
                g_fb = regress.Game(folder, build)
            gr_fb, calls_fb = run_check(rev_ok, rev_ok, g_fb)
            self.assertEqual(gr_fb['status'], 'ERROR')
            self.assertEqual(calls_fb, 0)
            self.assertEqual(gr_fb['extraction']['status'], 'untested')
            self.assertIn('existing build shader map contains no shaders', gr_fb['extraction']['reason'])


if __name__ == '__main__':
    unittest.main()
