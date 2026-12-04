"""The wall clock on the shader build's waits (dmsh_pch.watch_children, installed by own_compilers.py): one shader
whose translator or Metal compile never returned left the build at its last progress line with no message, no timeout
and nothing to read, because a batch's results are read in the order they were handed out (GitHub issue #3661). The
clock names the seconds it waited, the child processes still running - a Metal compile names its shader in its
arguments - and the two levers. DMSH_SHADER_TIMEOUT sets the seconds, 0 leaves the waits as they were. No game, no
compiler and no shader are needed: the children are sleeps."""
import concurrent.futures
import importlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import unittest
from unittest import mock

TOOLS = Path(__file__).resolve().parents[2] / 'gfx/tools'
sys.path.insert(0, str(TOOLS))
import dmsh_pch   # noqa: E402

EX = concurrent.futures.ThreadPoolExecutor(4)
RESULT = concurrent.futures.Future.result


def sleeper(marker):
    """A real child process of this test process, naming itself in its own arguments: /bin/sh execs a single command
    away and loses them, python keeps the -c source in argv"""
    return subprocess.Popen([sys.executable, '-c', f'import time; time.sleep(30)  # {marker}'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def pending(seconds, value='never'):
    """A future that will only hold its value after `seconds`"""
    return EX.submit(lambda: (threading.Event().wait(seconds), value)[1])


class mock_env:
    def __init__(self, **kw): self.kw = kw

    def __enter__(self):
        self.old = {k: os.environ.get(k) for k in self.kw}
        os.environ.update(self.kw)
        return self

    def __exit__(self, *_):
        for k, v in self.old.items():
            os.environ.pop(k, None) if v is None else os.environ.update({k: v})


class WatchChildren(unittest.TestCase):
    def setUp(self):
        dmsh_pch.watch_children(timeout=1)
        self.addCleanup(self.restore)

    def tearDown(self):
        self.restore()
        os.environ.pop('DMSH_SHADER_TIMEOUT', None)
        importlib.reload(dmsh_pch)

    @staticmethod
    def restore():
        concurrent.futures.Future.result = RESULT

    def test_a_result_in_time_comes_back(self):
        self.assertEqual(EX.submit(lambda: 'done').result(), 'done')
        self.assertEqual(pending(0.1, 'slow').result(timeout=30), 'slow')

    def test_late_names_the_seconds_the_levers_and_the_child(self):
        child = sleeper('watch-children-marker')
        try:
            with self.assertRaises(SystemExit) as e:
                pending(30).result()
        finally:
            child.kill(); child.wait()
        msg = str(e.exception.code)
        self.assertTrue(msg.startswith('[RED] '), msg)
        for want in ('1 s', 'DMSH_SHADER_TIMEOUT=0', 'DMSH_PROCS=0', 'watch-children-marker'):
            self.assertIn(want, msg)

    def test_nothing_running_says_so(self):
        with mock.patch.object(dmsh_pch, 'running_children', lambda limit=4: []):   # the build stopped its children
            with self.assertRaises(SystemExit) as e:
                pending(30).result()
        self.assertIn('no build process is running', str(e.exception.code))

    def test_zero_leaves_the_waits_as_they_were(self):
        concurrent.futures.Future.result = RESULT
        with mock_env(DMSH_SHADER_TIMEOUT='0'):
            importlib.reload(dmsh_pch)
            dmsh_pch.watch_children()
            self.assertIs(concurrent.futures.Future.result, RESULT)   # nothing installed
            self.assertEqual(pending(0.1, 'slow').result(), 'slow')

    def test_the_default_comes_from_the_environment(self):
        concurrent.futures.Future.result = RESULT
        with mock_env(DMSH_SHADER_TIMEOUT='0.05'):
            importlib.reload(dmsh_pch)
            self.assertEqual(dmsh_pch.CHILD_TIMEOUT, 0.05)
            dmsh_pch.watch_children()
            with self.assertRaises(SystemExit) as e:
                pending(30).result()
            self.assertIn('0.05 s', str(e.exception.code))


class RunningChildren(unittest.TestCase):
    def test_finds_a_child_two_levels_down(self):
        """The Metal compile is a process of a worker process, so the walk has to go down two levels and not stop at
        the direct children. The shell stays because of the `&`, so the tree really is this process, the shell, python"""
        nested = subprocess.Popen(['/bin/sh', '-c', f'{sys.executable} -c "import time; time.sleep(30)  # two-level-marker" & wait'],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            found = '\n'.join(dmsh_pch.running_children(limit=50))
            self.assertIn('two-level-marker', found)
        finally:
            os.killpg(nested.pid, signal.SIGKILL)   # both levels: the shell and the python under it
            nested.wait()

    def test_a_long_command_keeps_its_end(self):
        """A Metal compile names its shader at the end of its arguments, so that is the part a message may not lose"""
        long = sleeper('x' * 200 + ' end-marker -o /tmp/0000f443951fbc50_b.metallib')   # a long -c source, then the names that matter
        try:
            found = '\n'.join(dmsh_pch.running_children(limit=50))
            self.assertIn('end-marker', found)
            self.assertIn(' … ', found)
        finally:
            long.kill(); long.wait()

    def test_the_workers_are_one_line(self):
        """The build gives every forked worker its own command line, so without counting them the message is the same
        line four times and no room left for the child that matters"""
        same = [sleeper('worker-twin') for _ in range(3)]
        try:
            found = '\n'.join(dmsh_pch.running_children(limit=6))
            self.assertIn('3 × ', found)
            self.assertEqual(found.count('worker-twin'), 1)
        finally:
            for c in same:
                c.kill(); c.wait()

    def test_a_stranger_is_not_named(self):
        self.assertNotIn('launchd', '\n'.join(dmsh_pch.running_children(limit=200)))   # pid 1, nobody's child here


if __name__ == '__main__':
    unittest.main()
