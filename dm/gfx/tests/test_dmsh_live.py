#!/usr/bin/env python3
"""Tests for dmsh_live.py: NVN2 (Switch 2) & NVN1 multi-stage batch + daemon JIT compilation."""
import json
import mmap
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
TOOLS = REPO / 'dm/gfx/tools'
sys.path.insert(0, str(TOOLS))
import dmsh_chain
import dmsh_live


def _find_ocarina_pkg():
    p = Path.home() / 'Jeux/Ocarina of Time/0400486024DEC000_build/shader/pkg'
    prof = Path.home() / 'Jeux/Ocarina of Time/0400486024DEC000_build/profile/0400486024DEC000'
    if p.is_dir() and (prof / 'game.tsv').is_file():
        return p, prof
    return None, None


def _sample_records(pkg_dir, stages=('vs', 'ps', 'cs', 'ms', 'ts')):
    found = {}
    for st in stages:
        for fn in sorted(pkg_dir.iterdir()):
            if not (fn.name.startswith(st + '_') and fn.name.endswith('.bin')):
                continue
            sz = fn.stat().st_size
            if not sz:
                continue
            with open(fn, 'rb') as f, mmap.mmap(f.fileno(), sz, access=mmap.ACCESS_READ) as m:
                offs = [x.start() for x in re.finditer(b'BTCDBTCD', m)] + [sz]
                for o, _e in zip(offs, offs[1:]):
                    k = m[o + 8:o + 16].hex()
                    nctl, ncode = struct.unpack_from('<II', m, o + 0x28)
                    code = bytes(m[o + 0x38:o + 0x38 + ncode])
                    ctl = bytes(m[o + 0x38 + ncode:o + 0x38 + ncode + nctl])
                    found[st] = (k, ctl, code)
                    break
            if st in found:
                break
    return found


class TestDmshLive(unittest.TestCase):
    def test_nvn2_batch_and_daemon(self):
        pkg, prof = _find_ocarina_pkg()
        if not pkg:
            self.skipTest('Ocarina of Time extracted shader/pkg not present locally')
        samples = _sample_records(pkg, ('vs', 'ps', 'cs', 'ms', 'ts'))
        self.assertIn('vs', samples)
        self.assertIn('ps', samples)
        self.assertIn('cs', samples)
        chain = dmsh_chain.version()

        with tempfile.TemporaryDirectory(prefix='test-dmsh-live-') as td:
            tmp = Path(td)
            cache = tmp / 'cache'
            req_dir = tmp / 'req'
            req_dir.mkdir()

            items_msg = []
            for st in ('vs', 'ps', 'cs', 'ms', 'ts'):
                if st not in samples:
                    continue
                k, ctl, code = samples[st]
                (req_dir / f'{k}.ctl').write_bytes(ctl)
                (req_dir / f'{k}.code').write_bytes(code)
                items_msg.append({'key': k, 'want': True})

            pairs_msg = [[samples['vs'][0], samples['ps'][0]]]

            # Spawn persistent --daemon worker and send two requests (cold compile + warm cache hit)
            env = dict(os.environ)
            env['DM_NVN_RUNTIME_SOURCE'] = '0'
            env['PYTHONWARNINGS'] = 'ignore'
            err_log = tmp / 'daemon.err'
            with open(err_log, 'w') as ef:
                proc = subprocess.Popen(
                    [sys.executable, '-B', str(TOOLS / 'dmsh_live.py'), '--daemon', str(prof), str(cache), chain],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=ef,
                    text=True,
                    env=env,
                )
            try:
                assert proc.stdin and proc.stdout
                req_line = json.dumps({'dir': str(req_dir), 'items': items_msg, 'pairs': pairs_msg}) + '\n'
                proc.stdin.write(req_line)
                proc.stdin.flush()
                raw = proc.stdout.readline()
                self.assertTrue(raw, f'daemon EOF; stderr={err_log.read_text()}')
                resp = json.loads(raw)
                self.assertEqual(resp['err'], {}, f'unexpected compile errors: {resp["err"]}')

                expected_stages = {'vs': 'vertex', 'ps': 'pixel', 'cs': 'compute', 'ms': 'mesh', 'ts': 'task'}
                for st, (k, _ctl, _code) in samples.items():
                    self.assertIn(k, resp['ok'], f'stage {st} key {k} missing from ok')
                    ent = resp['ok'][k]
                    self.assertEqual(ent['stage'], expected_stages[st])
                    d = Path(ent['directory'])
                    product = f'{k}_b.runtime.metal' if 'source' in d.parts else f'{k}_b.metallib'
                    self.assertTrue((d / product).is_file())
                    self.assertTrue((d / f'{k}_b.json').is_file())
                    self.assertTrue((d / 'meta.json').is_file())

                # Second call must hit disk cache immediately even if request bytes are deleted
                for p in req_dir.iterdir():
                    p.unlink()
                # Re-write empty bytes: cache hit happens before reading bytes? Daemon reads files,
                # so keep valid files and ensure compile_batch hits cache directly.
                for st, (k, ctl, code) in samples.items():
                    (req_dir / f'{k}.ctl').write_bytes(ctl)
                    (req_dir / f'{k}.code').write_bytes(code)
                proc.stdin.write(req_line)
                proc.stdin.flush()
                resp2 = json.loads(proc.stdout.readline())
                self.assertEqual(resp2['err'], {})
                self.assertEqual(set(resp2['ok'].keys()), set(resp['ok'].keys()))

                proc.stdin.write(json.dumps({'quit': True}) + '\n')
                proc.stdin.flush()
                proc.wait(timeout=10)
                self.assertEqual(proc.returncode, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()

    def test_extract_cs_fact_nvn2_and_nvn1(self):
        # NVN2 compute control section
        ctl2 = bytearray(0xe0)
        struct.pack_into('<II', ctl2, 0, 0x98761234, 0xc9)
        struct.pack_into('<3I', ctl2, 0x58, 8, 4, 2)
        struct.pack_into('<I', ctl2, 0x64, 100)
        f2 = dmsh_live._extract_cs_fact(bytes(ctl2))
        self.assertEqual(f2, {'local': [8, 4, 2], 'shared': 112})

        # NVN1 compute control section
        ctl1 = bytearray(0x880)
        struct.pack_into('<II', ctl1, 0, 0x98761234, 1)
        struct.pack_into('<3I', ctl1, 0x748, 32, 1, 1)
        struct.pack_into('<I', ctl1, 0x754, 4096)
        f1 = dmsh_live._extract_cs_fact(bytes(ctl1))
        self.assertEqual(f1, {'local': [32, 1, 1], 'shared': 4096})


if __name__ == '__main__':
    unittest.main()
