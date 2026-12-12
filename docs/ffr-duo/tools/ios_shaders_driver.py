#!/usr/bin/env python3
# FFR round 7B: run only the pipeline's iOS shader stage (build_ipa_from_nsp.build_shaders, PLATFORM ios)
# in an isolated scratch build folder S (APFS clones of shader/pkg + cache db + memos, copy of the derived profile),
# so the live build's Mac library (shader/cache/b-*.img, used by the round-7 dmhost job via DM_MSL_DIR) and its
# profile tables are never removed or rewritten. Result: S/shader/ios/b-<chain>.img + .key, to be moved into B/shader/ios.
import os, sys, time, getpass
from pathlib import Path
repo, S, B = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
sys.path.insert(0, str(repo / 'scripts'))
import build_ipa_from_nsp as b
b.PROG = b.Progress('lines'); b.PROG.plan(1)
env = b.tool_env()
env.setdefault('USER', getpass.getuser()); env.setdefault('J', str(os.cpu_count() or 8))
py = sys.executable; env['DM_PYTHON'] = py
pdir = S / 'profile'
os.environ['DM_GAMES_DIR'] = env['DM_GAMES_DIR'] = str(pdir)
os.environ['DM_GAMES_FIRST'] = env['DM_GAMES_FIRST'] = '1'
g = b.gamemod.load('0100606026F12000')
print('profile dir:', g.dir, flush=True)
assert str(g.dir).startswith(str(S)), 'profile not the scratch copy'
env.update(DM_GAME=g.id, DM_ROOT=str(S), WORK=str(S / 'tmp'))
xlate = repo / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate'
b.check_prereqs(env, xlate, False)
b.check_metal(py, repo, env)
sh, logs = S / 'shader', S / 'logs'
pkey = b.package_key(sh / 'pkg')
assert pkey == b.package_key(B / 'shader/pkg'), 'scratch pkg differs from live pkg'
gpus = b.ios_gpus('', g, '')
pull = b.ios_wants_pulling(g, gpus, True, env)
print(f'chain {b.chain_of(repo)} gpus {gpus} pull {pull} J {env["J"]}', flush=True)
t0 = time.time()
out = b.build_shaders(py, repo, sh, xlate, env, logs, g, pkey, False, None, pull)
b.PROG.end()
print(f'DONE out={out} secs={time.time() - t0:.0f}', flush=True)
