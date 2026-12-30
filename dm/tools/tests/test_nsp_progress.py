"""NSP script progress (scripts/build_ipa_from_nsp.py --progress): the json mode's events, a count held back and sent by the ticker, a failed step's log tail,
and the human modes' lines; no game files, keys or Xcode needed (temporary files only in a temporary folder)."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[3] / 'scripts/build_ipa_from_nsp.py'
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', SCRIPT)
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)

class OneTick:
    """A ticker stop event that lets one tick through"""
    def __init__(self): self.n = 0
    def wait(self, timeout): self.n += 1; return self.n > 1
    def is_set(self): return False

class Json(unittest.TestCase):
    def setUp(self):
        self.now, self.out = 100.0, io.StringIO()
        self.prog = nsp.Progress('json')
        for cm in (contextlib.redirect_stdout(self.out), mock.patch.object(nsp.time, 'monotonic', side_effect=lambda: self.now),
                   mock.patch.object(nsp.threading, 'Thread'), mock.patch.object(nsp, 'PROG', self.prog)):   # no real ticker: the tests tick it themselves
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    def events(self, ev=None):
        return [e for e in map(json.loads, self.out.getvalue().splitlines()) if ev in (None, e['ev'])]

    def test_warned_stage_end(self):   # a stage that finished without what it makes (the pipeline archive): ok, with a warn flag the launcher can show
        self.prog.plan(2)
        self.prog.stage('Pipeline archive'); self.prog.end('failed, the app is packed without one', warn=True)
        self.prog.stage('pack'); self.prog.end('done')
        e = self.events('stage_end')
        self.assertEqual([(x['ok'], x.get('warn')) for x in e], [(True, True), (True, None)])

    def test_events(self):
        self.prog.plan(2)
        self.prog.stage('extract Pokémon', step='reading', done=0, total=10, unit='files', est=True)
        self.prog.set(step='writing', done=2, total=4)
        self.prog.say('[RED] two\nlines')
        self.prog.end('4 files')
        self.prog.stage('rewrite')
        self.prog.close(ok=False); self.prog.close(ok=False)
        es = self.events()
        self.assertEqual([e['ev'] for e in es], ['stage', 'progress', 'step', 'progress', 'say', 'stage_end', 'stage', 'progress', 'stage_end'])
        self.assertEqual([es[0][k] for k in ('k', 'n', 'name', 'step')], [1, 2, 'extract Pokémon', 'reading'])
        self.assertEqual([es[1][k] for k in ('frac', 'est', 'eta')], [0, True, None])
        self.assertEqual([es[3][k] for k in ('step', 'frac', 'unit', 'est')], ['writing', 0.5, '', False])   # a new step starts with no count
        self.assertEqual(es[4]['msg'], '[RED] two\nlines')
        self.assertEqual([es[5][k] for k in ('ok', 'summary')], [True, '4 files'])
        self.assertEqual([es[7][k] for k in ('done', 'total', 'frac')], [None, None, None])
        self.assertFalse(es[8]['ok'])
        self.assertIn('Pokémon', self.out.getvalue())   # not escaped

    def test_pipeline_archive_batches_and_prewarm(self):   # pso_offline.py's lines count on the stage's line; compute groups finish in any order
        self.prog.stage('Pipeline archive', step='applegpu_g16g (metal-tt)')
        lines = nsp.PsoLines()
        for line in ('pso_offline: 2 pairs: 2 bases',
                     'pso_offline: applegpu_g16g: batch 1/3: 1000 bases, compiling or checking cache',
                     'pso_offline: applegpu_g16g: batch 1/3: ready (compiled)',
                     'pso_offline: applegpu_g16g: batch 2/3: 1000 bases, compiling or checking cache',
                     'pso_offline: applegpu_g16g: batch 3/3: ready (reused)'):
            lines(line); self.now += 1
        lines('pso_offline: applegpu_g16g: merging 3 batches'); self.now += 1
        lines('pso_offline: prewarm: 2 R and M rows')
        es = [e for e in self.events() if e['ev'] in ('step', 'progress')]
        compile_counts = [(e['done'], e['total'], e['unit']) for e in es if e['ev'] == 'progress' and e['step'] == 'applegpu_g16g: compiling']
        self.assertEqual(compile_counts, [(0, 3, 'batches'), (1, 3, 'batches'), (2, 3, 'batches')])   # batch 2 start does not push a duplicate done=1 sample
        steps = [e['step'] for e in es if e['ev'] == 'step']
        self.assertEqual(steps, ['applegpu_g16g: compiling', 'applegpu_g16g: merging 3 batches (metal-pack)', 'prewarm: 2 R and M rows'])

    def test_pipeline_eta_restarts_for_compute(self):
        # Serial render batches, then the much smaller compute batches that run concurrently and finish out of order.
        self.prog.stage('Pipeline archive')
        lines = nsp.PsoLines()
        with mock.patch.object(nsp.time, 'time', side_effect=lambda: self.now):
            for seconds, line in [(0, 'render batch 1/35: 1000 bases, compiling or checking cache'),
                                  (30, 'render batch 1/35: ready (compiled)'),
                                  (1, 'compute batch 1/258: 16 compute pipelines, compiling or checking cache'),
                                  (2, 'compute batch 2/258: ready (compiled)'),
                                  (2, 'compute batch 1/258: ready (reused)'),
                                  (2, 'compute batch 4/258: 16 compute pipelines, compiling or checking cache'),
                                  (0, 'compute batch 3/258: ready (compiled)'),
                                  (2, 'compute batch 4/258: ready (compiled)')]:
                self.now += seconds
                self.assertTrue(lines('pso_offline: applegpu_g17g: ' + line))
        self.prog.end()
        progress = [(e['step'], e['done'], e['total'], e['eta']) for e in self.events('progress') if e['done'] is not None]
        self.assertEqual(progress[0], ('g17g: render', 0, 35, None))
        self.assertEqual(progress[1], ('g17g: render', 1, 35, 34 * 30))
        self.assertEqual(progress[2], ('g17g: compute', 0, 258, None))
        self.assertEqual(progress[-1], ('g17g: compute', 4, 258, 254 * 2))

    def test_pipeline_kinds_and_architectures(self):
        self.prog.stage('app build')
        lines = nsp.PsoLines()
        for arch, kind, total in (('applegpu_g14s', 'render', 5), ('applegpu_g16g', 'compute', 2), ('g18p', 'render', 2)):
            lines(f'pso_offline: {arch}: {kind} batch 1/{total}: 16 {"bases" if kind == "render" else "compute pipelines"}, compiling or checking cache')
            self.now += 1
            lines(f'pso_offline: {arch}: {kind} batch 1/{total}: ready (reused)')
            e = self.events('progress')[-1]
            self.assertEqual((e['step'], e['done'], e['total'], e['unit']), (f'{arch.removeprefix("applegpu_")}: {kind}', 1, total, 'batches'))

    def test_prewarm_batches_are_a_bar(self):
        self.prog.stage('Pipeline archive', step='applegpu_g16g (metal-tt)')
        lines = nsp.PsoLines()
        for line in ('pso_offline: prewarm: applegpu_g16g: batch 1/3: 1000 pipelines, compiling ...',
                     'pso_offline: prewarm: applegpu_g16g: batch 1/3: ready (compiled, 20 MB in 5 s)',
                     'pso_offline: prewarm: applegpu_g16g: batch 2/3: ready (reused)',
                     'pso_offline: prewarm: applegpu_g16g: batch 3/3: ready (compiled, 10 MB in 2 s)'):
            self.assertTrue(lines(line)); self.now += 1
        es = [e for e in self.events() if e['ev'] in ('step', 'progress')]
        self.assertEqual([e['step'] for e in es if e['ev'] == 'step'], ['prewarm (applegpu_g16g)'])
        self.assertEqual([(e['done'], e['total'], e['unit']) for e in es if e['ev'] == 'progress' and e['done'] is not None],
                         [(0, 3, 'batches'), (1, 3, 'batches'), (2, 3, 'batches'), (3, 3, 'batches')])

    def test_ipa_watch_forwards_pso_progress(self):   # build_ipa.sh pipes pso_offline.py through t "$ln" into IpaWatch.line
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            self.prog.stage('app build', step='starting')
            w = nsp.IpaWatch(Path(__file__).resolve().parents[3], t, t / 'G.ipa')
            for line in ('[12:00:00] pipeline archive for g18p (metal-tt; minutes when its inputs changed)',
                         '[12:00:01] pso_offline: applegpu_g18p: render batch 1/1: 42 bases, compiling or checking cache',
                         '[12:00:02] pso_offline: applegpu_g18p: render batch 1/1: ready (compiled)',
                         '[12:00:03] pso_offline: applegpu_g18p: compute batch 1/1: 16 compute pipelines, compiling or checking cache',
                         '[12:00:04] pso_offline: applegpu_g18p: compute batch 1/1: ready (reused)',
                         '[12:00:05] pso_offline: applegpu_g18p: merging 2 batches',
                         '[12:00:06] pso_offline: prewarm: applegpu_g18p: prewarm-00.mtl4-json, metal-tt ...'):
                w.line(line); self.now += 1
        steps = [e['step'] for e in self.events('step')]
        self.assertEqual(steps, ['pipeline archive (metal-tt)', 'g18p: render', 'g18p: compute',
                                 'applegpu_g18p: merging 2 batches (metal-pack)', 'prewarm: applegpu_g18p: prewarm-00.mtl4-json, metal-tt ...'])
        counts = [(e['done'], e['total'], e['unit']) for e in self.events('progress') if e['step'] in ('g18p: render', 'g18p: compute')]
        self.assertEqual(counts, [(0, 1, 'batches'), (1, 1, 'batches')] * 2)

    def test_mac_prebuild_forwards_pairs_and_prewarm_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp); game = t / 'ex'; (game / 'RomFS').mkdir(parents=True)
            (t / 'shader_pairs.tsv').write_text('v\tf\n')
            g = mock.Mock(); g.table.side_effect = lambda n: t / n; g.get.return_value = ''
            host_lines = [
                (0, '[dm] [nvn-mtl] pipeline prebuild: 9591 shader pairs of /p/shader_pairs.tsv, 1 workers (tool)'),
                (120, '[dm] [nvn-mtl] pipeline prebuild: 1000 of 9591 pairs, 900 built, 100 already archived, 0 left to the draws, 0 failed, 120 s'),
                (10, '[dm] [nvn-mtl] [RED] pipeline prebuild: 2 pairs need a library file this app does not carry'),
                (10, '[dm] [nvn-mtl] pipeline prebuild: 3 pairs whose base failed are left to the draws'),
                (10, '[dm] [nvn-mtl] pipeline prebuild done: 9591 pairs, 9591 bases built, 0 already archived, 0 left to the draws, 0 failed, 150.0 s; 0 times'),
                (1, '[dm] [nvn-mtl] pipeline prebuild: 14189 prewarm lines of /p/pso_manifest.tsv.gz in 14000 tasks, 1 workers'),
                (10, '[dm] [nvn-mtl] pipeline prebuild: 2000 of 14189 prewarm lines, 1800 bases compiled, 50 already archived, 1 failed, 10 s'),
                (10, "[dm] [nvn-mtl] pipeline prebuild: the prewarm lists' 14189 lines in 20.0 s: 13739 render pipelines"),
                (1, '[dm] [nvn-mtl] pipeline prebuild: 5 captures found another of the same shader function under way (fn_claim)'),
            ]
            def fake_run(cmd, log, env=None, cwd=None, on_line=None):
                for dt, ln in host_lines:
                    self.now += dt
                    if on_line: on_line(ln)
            with mock.patch.object(nsp, 'run', fake_run), mock.patch.object(nsp.time, 'time', side_effect=lambda: self.now):
                nsp.mac_run(t, game, t / 'patched', t / 'dmhost', t / 'font', t / 'msl', None, 'nvn', 'en-US', {}, t / 'logs', g)
            steps = [e['step'] for e in self.events('step')]
            self.assertEqual(steps, ['prewarming'])
            progress = [(e['step'], e['done'], e['total'], e['unit'], e['eta']) for e in self.events('progress') if e['done'] is not None]
            self.assertEqual(progress, [
                ('building', 0, 9591, 'pairs', None),
                ('building', 1000, 9591, 'pairs', 8591 * 120 / 1000),
                ('building', 9591, 9591, 'pairs', None),
                ('prewarming', 0, 14189, 'lines', None),
                ('prewarming', 2000, 14189, 'lines', 12189 * 10 / 2000),
                ('prewarming', 14189, 14189, 'lines', None),
            ])
            # Cached pairs skip straight to prewarming; an empty prewarm list emits no count or step change
            self.out.seek(0); self.out.truncate(0)
            host_lines = [
                (0, '[dm] [nvn-mtl] pipeline prebuild: no pairs to build (prebuilt.tsv says it is done)'),
                (1, '[dm] [nvn-mtl] pipeline prebuild: 0 prewarm lines of /p/pso_user.tsv in 0 tasks, 8 workers'),
                (1, "[dm] [nvn-mtl] pipeline prebuild: the prewarm lists' 0 lines in 0.0 s: 0 render pipelines"),
                (1, '[dm] [nvn-mtl] pipeline prebuild: 50 prewarm lines of /p/pso_manifest.tsv in 50 tasks, 8 workers'),
                (5, '[dm] [nvn-mtl] pipeline prebuild: 25 of 50 prewarm lines, 25 bases compiled, 0 already archived, 0 failed, 5 s'),
            ]
            with mock.patch.object(nsp, 'run', fake_run), mock.patch.object(nsp.time, 'time', side_effect=lambda: self.now):
                nsp.mac_run(t, game, t / 'patched', t / 'dmhost', t / 'font', t / 'msl', None, 'nvn', 'en-US', {}, t / 'logs', g)
            self.assertEqual([e['step'] for e in self.events('step')], ['prewarming'])
            progress = [(e['step'], e['done'], e['total'], e['unit']) for e in self.events('progress') if e['done'] is not None]
            self.assertEqual(progress, [('prewarming', 0, 50, 'lines'), ('prewarming', 25, 50, 'lines')])

    def test_build_shaders_tail_and_regression_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp); sh, logs = t / 'sh', t / 'logs'; logs.mkdir()
            g = mock.Mock(); g.dir = t; g.id = '0100'; g.table.side_effect = lambda n: t / n
            def fake_run(cmd, log, env=None, cwd=None, on_line=None):
                log.write_text('shaders 2: ok 2\nshader cache: hit 1\n')
                nsp.shader_lib.write({'k_b.metallib': b'lib', 'inputs.tsv': b'game\t0100\ninputs\ta\n'}, str(sh / 'cache/b-NEW.img'))
            with mock.patch.object(nsp, 'chain_of', return_value='NEW'), mock.patch.object(nsp, 'run', fake_run), \
                 mock.patch.object(nsp, 'chain_tables', return_value=True), mock.patch.object(nsp, 'stale_shaders', return_value=None), \
                 mock.patch.object(nsp, 'shader_regressions'), mock.patch.object(nsp, 'prune_stale_chains'), mock.patch.object(nsp, 'prune_shader_cache'):
                nsp.build_shaders('py', t, sh, t / 'xlate', {'WORK': tmp}, logs, g, mac=True)
            steps = [e['step'] for e in self.events('step')]
            self.assertEqual(steps, ['checking for regressions', 'pruning old libraries and cache entries'])   # no duplicate library-image write when dmsh_build already wrote .img
            ends = self.events('stage_end')
            self.assertEqual(len(ends), 1); self.assertTrue(ends[0]['ok']); self.assertIn('2 of 2 shaders ready', ends[0]['summary'])
            # A legacy loose folder packed by pack_libraries does report writing the library image before stage_end
            self.out.seek(0); self.out.truncate(0)
            def fake_run_folder(cmd, log, env=None, cwd=None, on_line=None):
                log.write_text('shaders 1: ok 1\n')
                d = sh / 'cache/b-NEW'; d.mkdir(parents=True, exist_ok=True)
                (d / 'k_b.metallib').write_bytes(b'lib'); (d / 'inputs.tsv').write_text('game\t0100\ninputs\ta\n')
            with mock.patch.object(nsp, 'chain_of', return_value='NEW'), mock.patch.object(nsp, 'run', fake_run_folder), \
                 mock.patch.object(nsp, 'chain_tables', return_value=True), mock.patch.object(nsp, 'stale_shaders', return_value=None), \
                 mock.patch.object(nsp, 'shader_regressions'), mock.patch.object(nsp, 'prune_stale_chains'), mock.patch.object(nsp, 'prune_shader_cache'):
                nsp.build_shaders('py', t, sh, t / 'xlate', {'WORK': tmp}, logs, g, mac=True)
            self.assertIn('writing the Mac library image', [e['step'] for e in self.events('step')])
            # A regression failure ends the stage with ok=False through PROG.close, never ok=True first
            self.out.seek(0); self.out.truncate(0)
            with mock.patch.object(nsp, 'chain_of', return_value='NEW'), mock.patch.object(nsp, 'run', fake_run), \
                 mock.patch.object(nsp, 'chain_tables', return_value=True), mock.patch.object(nsp, 'stale_shaders', return_value=None), \
                 mock.patch.object(nsp, 'shader_regressions', side_effect=nsp.BuildError('regressed')):
                with self.assertRaisesRegex(nsp.BuildError, 'regressed'):
                    nsp.build_shaders('py', t, sh, t / 'xlate', {'WORK': tmp}, logs, g, mac=True)
            self.assertEqual(self.events('stage_end'), [])
            self.prog.close(ok=False)
            self.assertEqual([(e['ev'], e['ok']) for e in self.events('stage_end')], [('stage_end', False)])

    def test_count_held_back(self):
        self.prog.stage('rewrite', done=0, total=3, unit='modules')
        self.now += 1; self.prog.set(done=1)
        self.now += 0.1; self.prog.set(done=2)   # within JSON_INTERVAL of the last event
        self.prog._tick(OneTick())
        self.assertEqual([e['done'] for e in self.events('progress')], [0, 1])
        self.now += 0.5; self.prog._tick(OneTick())   # the ticker sends it
        self.assertEqual([e['done'] for e in self.events('progress')], [0, 1, 2])
        self.prog.set(done=3); self.prog.end()   # held back again, then sent before stage_end
        es = self.events()
        self.assertEqual([es[-2][k] for k in ('done', 'frac')], [3, 0.99])
        self.assertEqual(es[-1]['ev'], 'stage_end')

    def test_stale_eta_expires_once_in_json(self):
        with mock.patch.object(nsp.time, 'time', side_effect=lambda: self.now):
            self.prog.stage('rewrite', done=0, total=4, unit='modules')
            self.now += 18
            self.prog.set(done=3)
            self.assertEqual(self.events('progress')[-1]['eta'], 6.0)
            # Before expiry, ticking does not emit extra progress events.
            self.now += 3
            self.prog._tick(OneTick())
            self.assertEqual(len(self.events('progress')), 2)
            # Once the 6 s forecast passes, the ticker clears eta exactly once.
            self.now += 3
            self.prog._tick(OneTick())
            self.prog._tick(OneTick())
            ps = self.events('progress')
            self.assertEqual([(p['done'], p['eta']) for p in ps], [(0, None), (3, 6.0), (3, None)])
            # A later count after expiry computes a fresh ETA; ending after expiry skips a redundant eta: null before stage_end.
            self.prog.stage('compile', done=0, total=10, unit='batches')
            self.now += 10
            self.prog.set(done=1)
            self.assertEqual(self.events('progress')[-1]['eta'], 90.0)
            self.now += nsp.Progress.ETA_WINDOW   # 60 s without progress expires a long forecast too
            self.prog._tick(OneTick())
            self.assertIsNone(self.events('progress')[-1]['eta'])
            self.now += 10
            self.prog.set(done=2)   # (t0, 0) falls out of the 60 s window: 1 batch in 70 s → 8 left = 560 s
            self.assertEqual(self.events('progress')[-1]['eta'], 560.0)
            self.now += nsp.Progress.ETA_WINDOW
            self.prog.end()
            es = self.events()
            self.assertEqual([(e['ev'], e.get('done'), e.get('eta')) for e in es[-2:]],
                             [('progress', 2, 560.0), ('stage_end', None, None)])

    def test_unchanged_polls_do_not_refresh_eta_samples(self):
        with mock.patch.object(nsp.time, 'time', side_effect=lambda: self.now):
            self.prog.stage('extract', done=0, total=10, unit='B')
            for _ in range(70):
                self.now += 1
                self.prog.set(done=0)   # repeated unchanged polls keep the original (t0, 0) sample
            self.now += 10
            self.prog.set(done=2)
            # 2 units in 80 s → 8 units left = 320 s
            self.assertEqual(self.events('progress')[-1]['eta'], 320.0)
            for _ in range(nsp.Progress.ETA_WINDOW):
                self.now += 1
                self.prog.set(done=2)   # polling the same count cannot keep the ETA alive past ETA_WINDOW
            ps = self.events('progress')
            self.assertEqual([(p['done'], p['eta']) for p in ps], [(0, None), (2, 320.0), (2, None)])

    def test_no_prompt(self):
        with mock.patch.object(nsp, 'in_ipython', return_value=True), mock.patch('builtins.input') as inp:
            with self.assertRaisesRegex(nsp.BuildError, 'does not prompt'): nsp.ask('NSP folder: ', 'the NSP folder')
        inp.assert_not_called()

    def test_failed_step(self):
        self.prog.stage('child')
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'child.log'
            with self.assertRaisesRegex(nsp.BuildError, 'exit code 7'):
                nsp.run([sys.executable, '-c', 'import sys; print("out"); print("err", file=sys.stderr); sys.exit(7)'], log)
            self.assertEqual(sorted(log.read_text().split()), ['err', 'out'])
        es = self.events()
        self.assertEqual([e['ev'] for e in es], ['stage', 'progress', 'stage_end', 'say'])
        self.assertFalse(es[2]['ok'])
        self.assertTrue('out' in es[3]['msg'] and 'err' in es[3]['msg'])

    def test_game(self):   # which game the app is (issue #1627): the event, then the message for people
        app, icon = Path('/b/Zelda.app'), Path('/b/x/extract/v131072/icon.jpg')
        build = Path('/b/0400486024DEC000_build')
        nsp.say_game(0x0400486024DEC000, 'The Legend of Zelda', '1.0', 'org.nxnative.0400486024dec000', app, icon, build)
        nsp.say_game(0x0400486024DEC000, 'Zelda', '1.0', 'b', None, None)   # an Xcode project, a game without an icon
        es = self.events()
        self.assertEqual([e['ev'] for e in es], ['game', 'say', 'game', 'say'])
        self.assertEqual({k: v for k, v in es[0].items() if k != 't'}, {'ev': 'game', 'title_id': '0400486024DEC000', 'name': 'The Legend of Zelda', 'version': '1.0',
                                                                   'bundle_id': 'org.nxnative.0400486024dec000', 'out': str(app), 'icon': str(icon),
                                                                   'build': str(build)})
        self.assertIn(f'; app: {app}', es[1]['msg'])
        self.assertEqual((es[2]['out'], es[2]['icon'], es[2]['build']), (None, None, None))
        self.assertNotIn('; app:', es[3]['msg'])
        self.prog.mode = 'lines'; nsp.say_game(1, 'Zelda', '1.0', 'b', Path('/b/z.ipa'), None)   # the human modes get only the message
        self.assertNotIn('"ev"', self.out.getvalue().splitlines()[-1])

    def test_extract_nup_keeps_byte_total_on_unpacking_and_counts_siblings(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex = Path(tmp) / 'extract'
            watched = []
            real_watch = self.prog.watch
            def capture_watch(poll):
                watched.append(poll); real_watch(poll)
            def apply_poll():
                r = watched[-1]()
                if r: self.now += 1; self.prog.set(**r)
                return r
            counts = []
            def fake_pack(n, k, base, app, dst, say=None, step=lambda s: None, note=None):
                progs = dst / nsp.pack_nup.PROGRAMS
                progs.mkdir(parents=True)
                (progs / '2.img').write_bytes(b'x' * 9999)   # stale later image from an earlier build
                step('checking the image')
                self.assertIsNone(apply_poll())
                step('unpacking')
                (dst / 'RomFS.img.part').write_bytes(b'a' * 1000)
                apply_poll()
                counts.append(self.prog._count(self.prog.cur))
                (dst / 'RomFS.img.part').unlink()
                (dst / 'RomFS.img').write_bytes(b'a' * 1500)
                self.assertIsNone(apply_poll())
                step('unpacking')
                (progs / '0.img.part').write_bytes(b'b' * 500)
                apply_poll()
                (progs / '0.img.part').unlink()
                (progs / '0.img').write_bytes(b'b' * 1000)
                (progs / '2.img.part').write_bytes(b'c' * 300)
                apply_poll()
                (progs / '2.img.part').unlink()
                (progs / '2.img').write_bytes(b'c' * 1500)
                return 'packed'
            with mock.patch.object(self.prog, 'watch', side_effect=capture_watch), \
                 mock.patch.object(nsp.pack_nup, 'sibling_romfs', return_value={2: [], 0: []}), \
                 mock.patch.object(nsp.pack_nup, 'romfs_bytes', side_effect=AssertionError('sized twice')), \
                 mock.patch.object(nsp.pack_nup, 'pack_version', side_effect=fake_pack):
                nsp.extract_nup(ex, 'v0', object(), None, 0x0400, object(), total=4000)
        by_step = [(e['step'], e['done'], e['total'], e['unit'], e['est'], e['frac']) for e in self.events('progress')]
        self.assertIn(('checking the image', None, None, '', False, None), by_step)
        unpack = [row for row in by_step if row[0] == 'unpacking' and row[1] is not None]
        self.assertEqual(unpack, [
            ('unpacking', 1000, 4000, 'B', True, 0.25),
            ('unpacking', 2000, 4000, 'B', True, 0.5),
            ('unpacking', 2800, 4000, 'B', True, 0.7),
        ])
        self.assertEqual(counts, ['1.0/~3.9 KB'])

    def test_extract_dump_counts_sibling_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            ex = Path(tmp) / 'extract'
            watched = []
            real_watch = self.prog.watch
            def capture_watch(poll):
                watched.append(poll); real_watch(poll)
            def apply_poll():
                r = watched[-1]()
                if r: self.now += 1; self.prog.set(**r)
                return r
            def fake_pack(src, app, dst, say=None, under=None, siblings=None):
                progs = dst / nsp.pack_nup.PROGRAMS
                progs.mkdir(parents=True)
                (dst / 'RomFS.img.part').write_bytes(b'a' * 600)
                apply_poll()
                (dst / 'RomFS.img.part').unlink()
                (dst / 'RomFS.img').write_bytes(b'a' * 1000)
                (progs / '0.img.part').write_bytes(b'b' * 500)
                apply_poll()
                (progs / '0.img.part').unlink()
                (progs / '0.img').write_bytes(b'b' * 2000)
            with mock.patch.object(self.prog, 'watch', side_effect=capture_watch), \
                 mock.patch.object(nsp.pack_dump, 'pack_version', side_effect=fake_pack):
                nsp.extract_dump(ex, 'v0', Path(tmp), 0x0400, total=3000, siblings={0: Path(tmp)})
        counts = [(e['done'], e['total'], e['unit'], e['est'], e['frac']) for e in self.events('progress') if e['done'] is not None]
        self.assertEqual(counts, [
            (600, 3000, 'B', True, 0.2),
            (1500, 3000, 'B', True, 0.5),
        ])

class ShadersStale(unittest.TestCase):
    """build_shaders tells a front end (event shaders_stale, json mode) that cached libraries cannot be reused, once, before it rebuilds them"""
    class Stop(Exception): pass

    def run_step(self, mode, chain_dir=None, digest='aaaa', stamp=None, caches=None, keys=('x',), mac=True, reuse=False):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            sh = Path(tmp) / 'sh'
            if caches is None: caches = [('cache', chain_dir or 'b-OLD', ('x',), stamp)]
            for target, chain, cached, inputs in caches:
                d = sh / target / chain; d.mkdir(parents=True)
                for key in cached: (d / f'{key}_b.metallib').write_text('')
                if inputs: (d / 'inputs.tsv').write_text(f'game\tg\ninputs\t{inputs}\n')
            (Path(tmp) / 'shader_map.tsv').write_text(''.join(f'p.bin\t{i}\tvs\t{k}\tsrc\n' for i, k in enumerate(keys)))
            prog = nsp.Progress(mode)
            g = mock.Mock(); g.dir = Path(tmp); g.table.side_effect = lambda name: Path(tmp) / name
            done = subprocess.CompletedProcess([], 0, stdout=f'{digest}\n', stderr='')
            with contextlib.redirect_stdout(out), mock.patch.object(nsp, 'PROG', prog), mock.patch.object(nsp.threading, 'Thread'), \
                 mock.patch.object(nsp, 'chain_of', return_value='NEW'), mock.patch.object(nsp.subprocess, 'run', return_value=done), \
                 mock.patch.object(nsp, 'run', side_effect=self.Stop) as build, mock.patch.object(nsp, 'rmtree'), \
                 mock.patch.object(nsp, 'fingerprint', return_value='K'), mock.patch.object(nsp, 'reused', return_value='ready' if reuse else None), \
                 mock.patch.object(nsp, 'chain_tables', return_value=True):
                args = ('py', Path(tmp), sh, Path(tmp) / 'xlate', {'WORK': tmp}, Path(tmp), g)
                if reuse:
                    nsp.build_shaders(*args, pkg_key='P', mac=mac)
                    build.assert_not_called()
                else:
                    with self.assertRaises(self.Stop): nsp.build_shaders(*args, mac=mac)
        return out.getvalue()

    def events(self, text): return [e for e in (json.loads(l) for l in text.splitlines()) if e['ev'] == 'shaders_stale']

    def test_chain_changed(self):
        es = self.events(self.run_step('json'))
        self.assertEqual(len(es), 1)
        self.assertEqual([es[0][k] for k in ('reason', 'old', 'new', 'count')], ['chain', 'b-OLD', 'b-NEW', 1])

    def test_inputs_changed(self):
        es = self.events(self.run_step('json', chain_dir='b-NEW', digest='bbbb', stamp='aaaa'))
        self.assertEqual([es[0][k] for k in ('reason', 'old', 'new', 'count')], ['inputs', 'aaaa', 'bbbb', 1])

    def test_current_has_no_event(self):
        self.assertEqual(self.events(self.run_step('json', chain_dir='b-NEW', digest='aaaa', stamp='aaaa')), [])

    def test_partial_current_chain_still_reports_stale(self):
        caches = [('cache', 'b-OLD', ('a', 'b'), 'aaaa'), ('cache', 'b-NEW', ('a',), None)]
        es = self.events(self.run_step('json', caches=caches, keys=('a', 'b')))
        self.assertEqual(len(es), 1)
        self.assertEqual([es[0][k] for k in ('reason', 'old', 'new', 'count')], ['chain', 'b-OLD', 'b-NEW', 2])

    def test_current_mac_does_not_hide_stale_ios(self):
        caches = [('cache', 'b-NEW', ('x',), 'aaaa'), ('ios', 'b-OLD', ('x',), 'aaaa')]
        es = self.events(self.run_step('json', caches=caches, mac=False))
        self.assertEqual(len(es), 1)
        self.assertEqual([es[0][k] for k in ('reason', 'count')], ['chain', 2])

    def test_count_uses_current_keys_not_historical_copies(self):
        caches = [('cache', 'b-OLD', ('a', 'removed'), 'aaaa'), ('cache', 'b-OLDER', ('a',), 'aaaa')]
        es = self.events(self.run_step('json', caches=caches, keys=('a', 'b', 'b')))
        self.assertEqual(es[0]['count'], 2)   # a and b, once each; removed is no longer built

    def test_count_includes_both_selected_targets(self):
        caches = [('cache', 'b-NEW', ('x',), 'aaaa'), ('ios', 'b-NEW', ('x',), 'aaaa')]
        es = self.events(self.run_step('json', caches=caches, digest='bbbb', mac=False))
        self.assertEqual([es[0][k] for k in ('reason', 'count')], ['inputs', 2])

    def test_ios_only_count_excludes_old_mac_libraries(self):
        caches = [('cache', 'b-OLD', ('x',), 'aaaa'), ('ios', 'b-OLD', ('x',), 'aaaa')]
        es = self.events(self.run_step('json', caches=caches, mac=False))
        self.assertEqual(es[0]['count'], 1)

    def test_unselected_mac_stamp_has_no_event(self):
        caches = [('cache', 'b-NEW', (), 'old'), ('ios', 'b-NEW', ('x',), 'aaaa')]
        self.assertEqual(self.events(self.run_step('json', caches=caches, mac=False)), [])

    def test_completed_current_chain_ignores_old_folders(self):
        caches = [('cache', 'b-OLD', ('x',), 'old'), ('cache', 'b-NEW', ('x',), 'aaaa')]
        self.assertEqual(self.events(self.run_step('json', caches=caches)), [])

    def test_no_cached_libraries_has_no_event(self):
        self.assertEqual(self.events(self.run_step('json', caches=[])), [])

    def test_reused_libraries_have_no_event(self):
        self.assertEqual(self.events(self.run_step('json', chain_dir='b-NEW', stamp='aaaa', reuse=True)), [])

    def test_event_precedes_rebuild_with_same_message(self):
        es = [json.loads(line) for line in self.run_step('json').splitlines()]
        stale = next(i for i, e in enumerate(es) if e['ev'] == 'shaders_stale')
        self.assertIsInstance(es[stale]['t'], (int, float))
        self.assertEqual(es[stale + 1]['ev'], 'say')
        self.assertIn('[NOTE] cached shader libraries cannot be reused', es[stale + 1]['msg'])

    def test_no_json_unless_asked(self):
        for mode in ('bar', 'lines', 'off'):
            with self.subTest(mode=mode):
                out = self.run_step(mode)
                self.assertNotIn('shaders_stale', out)
                self.assertIn('[NOTE] cached shader libraries cannot be reused (b-OLD -> b-NEW)', out)


class Cli(unittest.TestCase):
    def test_argument_error_precedes_json_mode(self):
        r = subprocess.run([sys.executable, '-B', str(SCRIPT), '--progress', 'json', '--invalid-option'],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (2, ''))
        self.assertIn('usage:', r.stderr)
        self.assertIn('unrecognized arguments: --invalid-option', r.stderr)

    def test_json_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([sys.executable, '-B', str(SCRIPT), '--progress', 'json', str(Path(tmp) / 'missing'), '-k', str(Path(tmp) / 'keys')],
                               capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stderr), (1, ''))
        es = [json.loads(l) for l in r.stdout.splitlines()]
        self.assertTrue(es and all(e['ev'] == 'say' for e in es))
        self.assertIn('[RED] not a folder:', es[-1]['msg'])

class HumanModes(unittest.TestCase):
    def test_pipeline_bar_keeps_the_eta_in_view(self):
        prog = nsp.Progress('bar')
        with mock.patch.object(nsp, 'PROG', prog), mock.patch.object(nsp.threading, 'Thread'), mock.patch.object(nsp.time, 'time', return_value=0) as clock:
            prog.plan(6); prog.stage('Pipeline archive')
            lines = nsp.PsoLines()
            lines('pso_offline: applegpu_g17g: compute batch 1/258: 16 compute pipelines, compiling or checking cache')
            clock.return_value = 30
            lines('pso_offline: applegpu_g17g: compute batch 1/258: ready (compiled)')
            line = prog._line(prog.cur, 80)
            self.assertLess(len(line), 80)
            self.assertIn('1/258', line)
            self.assertIn('ETA 2:08:30', line)
            # Narrow widths drop the unit before clipping the ETA (also covering prewarm).
            clock.return_value = 600
            prog.set(step='prewarm (applegpu_g17g)', done=0, total=3, unit='batches')
            clock.return_value = 630
            prog.set(done=1)
            pw_line = prog._line(prog.cur, 80)
            self.assertLess(len(pw_line), 80)
            self.assertIn('1/3', pw_line)
            self.assertIn('ETA 1:00', pw_line)
            # Between counts, ETA counts down and disappears once its forecast passes or reaches ETA_WINDOW, and when done >= total.
            clock.return_value = 640
            self.assertIn('ETA 0:50', prog._line(prog.cur, 80))
            clock.return_value = 690
            self.assertNotIn('ETA', prog._line(prog.cur, 80))
            prog.set(done=3)
            self.assertNotIn('ETA', prog._line(prog.cur, 80))

    def test_lines(self):
        for mode in ('bar', 'lines', 'off'):
            with self.subTest(mode=mode), contextlib.redirect_stdout(io.StringIO()) as out:
                prog = nsp.Progress(mode); prog.plan(1)
                prog.stage('compile', done=0, total=10); ticker = prog.ticker
                prog.set(step='writing', done=1); prog.say('message'); prog.close()
                if ticker: ticker.join(2); self.assertFalse(ticker.is_alive())
            text = out.getvalue()
            self.assertIn('message', text)
            self.assertIn('✓ [1/1] compile', text)
            with contextlib.redirect_stdout(io.StringIO()) as out2:
                prog = nsp.Progress(mode); prog.plan(1); prog.stage('archive'); prog.end('failed', warn=True); prog.close()
            self.assertIn('⚠ [1/1] archive', out2.getvalue())
            self.assertEqual('\r' in text, mode == 'bar')
            self.assertEqual(ticker is None, mode == 'off')

if __name__ == '__main__':
    unittest.main()
