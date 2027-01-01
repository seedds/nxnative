"""shader_split.py's progress lines: the jobs are counted as they finish, in any order, while the results keep the job order; a worker that dies leaves its
jobs uncounted and a red line naming the files it could have held."""
import concurrent.futures as cf
import contextlib
import io
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import shader_split as split


class PooledProgressTests(unittest.TestCase):
    def test_a_slow_first_job_does_not_hold_the_count(self):
        release = threading.Event()
        def scan(job):   # job 0 is a large archive range: it finishes only after the others
            if job == 0 and not release.wait(10): raise TimeoutError('progress did not report the other 19 jobs')
            return job
        class Output(io.StringIO):
            def write(self, text):
                n = super().write(text)
                if text == 'progress: 19/20': release.set()
                return n
        lines = Output()
        with mock.patch.object(split._scan, 'scan_file', scan), cf.ThreadPoolExecutor(4) as ex, contextlib.redirect_stdout(lines):
            try: results = split.pooled(ex, list(range(20)), 20)
            finally: release.set()   # unblock the worker before the executor joins it if the scan fails
        self.assertEqual(results, list(range(20)))   # the job order, as pool.map gave it
        counts = [l for l in lines.getvalue().split('\n') if l.startswith('progress: ')]
        self.assertIn('progress: 19/20', counts)
        self.assertEqual(counts[-1], 'progress: 20/20')

    def test_batches_and_an_offset_count_every_job_once(self):
        lines = io.StringIO()
        with mock.patch.object(split._scan, 'scan_file', lambda job: job * 2), cf.ThreadPoolExecutor(3) as ex, contextlib.redirect_stdout(lines):
            results = split.pooled(ex, list(range(37)), 40, start=3, chunk=16)
        self.assertEqual(results, [j * 2 for j in range(37)])
        self.assertEqual(lines.getvalue().split('\n')[-2], 'progress: 40/40')   # the 3 jobs before, then all 37 of these

    def test_a_dead_worker_names_its_files_and_counts_no_lost_job(self):   # GitHub issue #3946: 'progress: 535/535', then BrokenProcessPool and no file named
        def scan(job):   # the largest file kills its worker, as macOS kills one that runs the Mac out of memory
            if job[1] == 'big.pak': os.kill(os.getpid(), 9)
            return job[1]
        with tempfile.TemporaryDirectory() as d:
            jobs = []
            for name, size in [('a.bin', 10), ('b.bin', 20), ('big.pak', 3 << 20), ('c.bin', 30)] + [(f'f{k}.bin', 40) for k in range(12)]:
                path = os.path.join(d, name); Path(path).write_bytes(b'x' * size); jobs.append((path, name))
            lines = io.StringIO()
            with mock.patch.object(split._scan, 'scan_file', scan), cf.ProcessPoolExecutor(2, mp_context=multiprocessing.get_context('fork')) as ex, contextlib.redirect_stdout(lines):
                with self.assertRaises(cf.process.BrokenProcessPool): split.pooled(ex, jobs, len(jobs))
        out = lines.getvalue().split('\n')
        counts = [int(l.split()[1].split('/')[0]) for l in out if l.startswith('progress: ')]
        self.assertTrue(counts and counts[-1] < len(jobs), f'the jobs a dead worker lost are not counted as done: {counts}')
        red = [l for l in out if l.startswith('[RED] ')]
        self.assertEqual(len(red), 1, out)
        self.assertIn('ended abruptly while scanning', red[0])
        self.assertRegex(red[0], r'(?:while scanning |: )big\.pak \(3\.0 MB\)')   # largest first, with its size

    def test_worker_death_during_submission_still_reports_lost_files(self):
        class BreakingPool:
            _max_workers = 2
            def __init__(self): self.calls = 0
            def submit(self, fn, batch):
                self.calls += 1
                f = cf.Future()
                if self.calls == 1: f.set_result(['ok'])
                elif self.calls == 2: f.set_exception(cf.process.BrokenProcessPool('worker died'))
                else: raise cf.process.BrokenProcessPool('pool already broken')
                return f
        lines = io.StringIO()
        with contextlib.redirect_stdout(lines):
            with self.assertRaises(cf.process.BrokenProcessPool):
                split.pooled(BreakingPool(), [(None, 'a.bin'), (None, 'crash.pak'), (None, 'later.bin')], 3)
        out = lines.getvalue().split('\n')
        self.assertIn('progress: 1/3', out)
        red = [l for l in out if l.startswith('[RED] ')]
        self.assertEqual(len(red), 1, out)
        self.assertIn('while scanning crash.pak.', red[0])

    def test_lost_files_formatting_and_deduplication(self):
        self.assertIn('one of these 3 files: 1, 2, 3.', split.lost_files([[1, 2], [3]]))
        many = split.lost_files([[(None, f'r{i}') for i in range(10)]])
        self.assertIn('r7 and 2 more.', many)
        with tempfile.TemporaryDirectory() as d:
            big = os.path.join(d, 'DATA1.bin'); Path(big).write_bytes(b'x' * (2 << 20))
            small = os.path.join(d, 'other.pak'); Path(small).write_bytes(b'x' * (1 << 20))
            sharded = split.lost_files([[(big, 'DATA1.bin', (i, i + 1))] for i in range(9)] + [[(small, 'other.pak')]])
            self.assertIn('one of these 2 files: DATA1.bin (2.0 MB), other.pak (1.0 MB).', sharded)
            single = split.lost_files([[(big, 'DATA1.bin', (0, 1))], [(big, 'DATA1.bin', (1, 2))]])
            self.assertIn('while scanning DATA1.bin (2.0 MB).', single)
            self.assertNotIn('likeliest', single)


if __name__ == '__main__':
    unittest.main()
