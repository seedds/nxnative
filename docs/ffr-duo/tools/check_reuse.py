"""Recompute the iOS shader reuse key for an FFR build folder (does the next build reuse shader/ios?). usage: check_reuse.py <repo> <game _build folder>"""
import os, sys, getpass
from pathlib import Path
repo, B = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
sys.path.insert(0, str(repo / 'scripts'))
import build_ipa_from_nsp as b
env = b.tool_env(); env.setdefault('USER', getpass.getuser()); py = sys.executable; env['DM_PYTHON'] = py
os.environ['DM_GAMES_DIR'] = env['DM_GAMES_DIR'] = str(B / 'profile'); os.environ['DM_GAMES_FIRST'] = env['DM_GAMES_FIRST'] = '1'
g = b.gamemod.load('0100606026F12000'); env.update(DM_GAME=g.id, DM_ROOT=str(B))
sh = B / 'shader'; chain = b.chain_of(repo); xlate = repo / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate'
pso, geo = (b.side_table(g, sh / 'pkg', n) for n in b.SPLIT_SIDE_TABLES)
key = b.fingerprint(b.package_key(sh / 'pkg'), ('files', b.chain_files(repo)), b.translator_key(xlate), b.shader_profile_key(py, repo, env, g), ('files', [pso, geo]), *b.toolchain(repo, env),
                    {k: env.get(k) for k in ('XLATE_DEBUG', 'XLATE_REDUCED')}, env=env)
libs = sh / 'ios' / f'b-{chain}'
note = b.reused(sh / 'ios' / f'b-{chain}.key', key)
print('profile', g.dir); print('key match:', note is not None, repr(note))
print('has_library:', b.shader_lib.has_library(libs), 'left_out_pulling:', b.shader_lib.left_out_pulling(libs))
print('tables name Mac stamp:', b.lib_head(sh / 'cache' / f'b-{chain}'), [ (g.table(n).read_text().partition("\n")[0]) for n, _, _ in b.CHAIN_TABLES])
print('metallibs in ios image:', sum(1 for _ in b.shader_lib.view(libs).glob('*_b.metallib')))
