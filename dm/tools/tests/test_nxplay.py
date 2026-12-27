#!/usr/bin/env python3
# scripts/nxplay.py: an agent that drives a lockstep game through DM_CTL gets an answer or a clear error in the time it asked for, never an open-ended wait
import importlib.util, os, tempfile, time, unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('nxplay', REPO / 'scripts/nxplay.py')
assert spec and spec.loader
nxplay = importlib.util.module_from_spec(spec); spec.loader.exec_module(nxplay)


class NxPlay(unittest.TestCase):
    def test_gives_up_with_a_message_when_no_host_answers(self):
        with tempfile.TemporaryDirectory() as d:
            g = nxplay.Game(os.path.join(d, 'ctl'), timeout=1)
            t0 = time.monotonic()
            with self.assertRaises(TimeoutError) as e:
                g.status()
            self.assertLess(time.monotonic() - t0, 3, 'status() waited past the timeout the caller set')
            self.assertIn('DM_CTL', str(e.exception), 'the error says what to check')

    def test_answers_from_the_status_file(self):   # the neighbour: a host that answers is read, so the timeout above is not a status() that always fails
        with tempfile.TemporaryDirectory() as d:
            g = nxplay.Game(os.path.join(d, 'ctl'), timeout=1)
            real_send = g.send

            def send(line):
                real_send(line)
                if line.startswith('status '):
                    with open(line.split(' ', 1)[1], 'w') as f: f.write('paused 1\nread 40\nframe 12\nguest_ns 5\n')
            g.send = send
            self.assertEqual(g.status(), {'paused': 1, 'read': 40, 'frame': 12, 'guest_ns': 5})


if __name__ == '__main__':
    unittest.main()
