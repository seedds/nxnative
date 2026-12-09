# dm/games/game.py's profile-key validation, on a synthetic profile: pso_gpu (the GPU architectures the app's offline pipeline archive is made for, beside pso_mtl4) takes, none and no others,
# and a profile without the key generates its header unchanged; the game's upscaler shaders (the launcher's Game's upscaler) are the compute shaders its shader map found in an NDSR pack, under any name or container;
# shader_sb_unaligned's define is 0 without the key and 1 with it on, and another value is refused
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
GAME = REPO / 'dm/games/game.py'
ID = '0100000000F0F000'
TSV = ('title_id\t' + ID + '\nname\tTest\nprogram_id\t' + ID + '\nmodules\tmain\nromfs_marker\tromfs.img\n'   # what a header needs beside the keys under test
       'mem_reserve\t0x100000\nmem_alias\t0x100000\nmem_stack\t0x100000\napp_pool\t0x100000\n')


def header(rows):
    """game.py header of a synthetic profile with these extra rows: (exit code, its output)"""
    with tempfile.TemporaryDirectory() as d:
        Path(d, ID).mkdir()
        (Path(d, ID) / 'game.tsv').write_text(TSV + rows)
        r = subprocess.run([sys.executable, str(GAME), 'header', ID, str(Path(d, ID) / 'game.h')],
                           env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
    return r.returncode, (r.stderr + r.stdout).strip()


class PsoGPU(unittest.TestCase):
    def test_valid_tokens(self):
        for rows in ('', 'pso_mtl4\ton\npso_gpu\tg18p\n', 'pso_mtl4\ton\npso_gpu\tapplegpu_g19p\n',   # without the key: the header is made as before, no message
                     'pso_mtl4\ton\npso_gpu\tg18p g19p\n', 'pso_mtl4\ton\npso_gpu\tg14s g15s g16s g17p\n'):
            rc, out = header(rows)
            self.assertEqual((rc, out), (0, ''), rows)

    def test_rejected_tokens(self):
        for rows in ('pso_gpu\tnone\n',                     # none is not a value: absence of the key says no archive of its own
                     'pso_mtl4\ton\npso_gpu\tg18p none\n', 'pso_gpu\tx g18p!\n', 'pso_gpu\tg14s g15s g16s g17p g18p\n',
                     'pso_gpu\tapplegpu_g19p,x\n', 'pso_gpu\tg\n', 'pso_gpu\tapplegpu_none\n'):
            rc, out = header(rows)
            self.assertNotEqual(rc, 0, rows)
            self.assertIn(': pso_gpu takes 1-4 whitespace-separated GPU architectures', out, rows)



MAP = ('# kind: evidence  Test shaders\n# column 5 records where each key first appears\npackage\tindex\tstage\tdm_ctl_sha16\tsource\n'
       'cs_other.bin\t1\tcompute\tc56db3d5a0f1b5af\t/Lib/agl/agl_resource.Nin_Ounce_NVN2.release.sarc.zs/agl_ndsr.pck#NDSR@0x124900\n'
       'cs_other.bin\t2\tcompute\t7629d857a0a93833\t/Lib/agl/agl_resource.Nin_Ounce_NVN2.debug.sarc.zs/agl_ndsr.pck#NDSR@0xeb4c0\n'
       'cs_other.bin\t3\tcompute\t7629d857a0a93833\t/Lib/agl/agl_resource.Nin_Ounce_NVN2.release.sarc.zs/agl_ndsr.pck#NDSR@0x124a00\n'   # a key twice: once
       'ps_other.bin\t4\tpixel\t0e423e497f1e3355\t/Lib/agl/agl_resource.Nin_Ounce_NVN2.release.sarc.zs/agl_ndsr.pck#NDSR@0x1247d8\n'   # the pack's draw shaders: not the upscaler
       'cs_other.bin\t5\tcompute\t0123456789abcdef\t/Lib/agl/agl_resource.Nin_Ounce_NVN2.release.sarc.zs/agl_common.sharcb#BAHS@0x40\n'
       'cs_other.bin\t6\tcompute\tfa3033d05c0a41d6\t/Lib/agl/agl_resource.Nin_Ounce_NVN2.release.sarc.zs/agl_ndsr_vr_light.pck#NDSR@0x84910\n'   # Ocarina of Time's sibling packs
       'cs_other.bin\t7\tcompute\t805f2de96bd6d78d\t/Bin/Nvn2-upper_left.ndsr#NDSR@0xc4500\n'   # the pack under another engine's name (Kirby Air Riders)
       'cs_other.bin\t8\tcompute\tddc729bcdb4c8df9\t/data.zip/66e36a907a6b7251#NDSR@0x12da#NDSR@0xec640\n'   # nested in another container (Star Fox)
       'cs_other.bin\t9\tcompute\tc2fc2ddd604c25e7\t/Movie/Ndve/Ndve-Nvn2-vid_seq5.dat.zs#NDSR@0x1000\n'   # the pack inside nn::ndve's movie file
       'cs_other.bin\t10\tcompute\tba079f68ae288dba\t/Movie/Ndve/Ndve-Nvn2-vid_seq5.dat.zs#NDVE@0x1423e8\n')   # that file's own movie network: not the pack's


def macros(shader_map):
    """The upscaler macros of a synthetic profile's header, with this shader map (None: none)"""
    with tempfile.TemporaryDirectory() as d:
        Path(d, ID).mkdir()
        (Path(d, ID) / 'game.tsv').write_text(TSV)
        if shader_map is not None: (Path(d, ID) / 'shader_map.tsv').write_text(shader_map)
        subprocess.run([sys.executable, str(GAME), 'header', ID, str(Path(d, ID) / 'game.h')], env={**os.environ, 'DM_GAMES_DIR': d}, check=True, capture_output=True)
        return [l for l in (Path(d, ID) / 'game.h').read_text().splitlines() if 'UPSCALER' in l]


class UpscalerKeys(unittest.TestCase):
    def test_from_shader_map(self):
        none = ['#define DM_GAME_UPSCALER_KEYS ""', '#define DM_GAME_UPSCALER_N 0']   # the launcher hides the setting
        self.assertEqual(macros(None), none)
        self.assertEqual(macros(MAP.split('cs_other.bin')[0]), none)
        self.assertEqual(macros(MAP), ['#define DM_GAME_UPSCALER_KEYS "7629d857a0a93833,805f2de96bd6d78d,c2fc2ddd604c25e7,c56db3d5a0f1b5af,ddc729bcdb4c8df9,fa3033d05c0a41d6"', '#define DM_GAME_UPSCALER_N 6'])


class BuildModules(unittest.TestCase):
    """Versions of a game with different modules (Mario Kart World: the base game has main subsdk0 sdk, 1.8.0 main subsdk0 subsdk1 sdk): each build row's own modules, in the load order
    of modules, go into the header for the host (main.c profile_modules picks the row of main's build), `game.py modules` gives the same list for a folder of rewritten modules, and a
    module a row names that modules does not list stays unloaded (Hades' subsdk0 and subsdk1)"""
    ROWS = ('modules\tmain subsdk0 subsdk1 sdk\n'
            'build\tv0\t1.0.0\tmain=' + 'a' * 32 + '\tsubsdk0=' + 'b' * 32 + '\tsdk=' + 'c' * 32 + '\n'
            'build\tv917504\t1.8.0\tmain=' + 'd' * 32 + '\tsubsdk1=' + 'e' * 32 + '\tsubsdk0=' + 'f' * 32 + '\tsdk=' + '1' * 32 + '\n')

    def run_game(self, rows, *args):
        with tempfile.TemporaryDirectory() as d:
            Path(d, ID).mkdir()
            (Path(d, ID) / 'game.tsv').write_text(TSV.replace('modules\tmain\n', '') + rows)
            args = [a.replace('{d}', d) for a in args]
            mods = Path(d, 'patched'); mods.mkdir()
            (mods / 'main.fixups.tsv').write_text('# PATCH_OFF\t0x1000\n# BUILD_ID\t' + 'd' * 32 + '\n')
            r = subprocess.run([sys.executable, str(GAME), *args], env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
            text = Path(d, 'game.h').read_text() if Path(d, 'game.h').exists() else ''
        return r, text

    def test_header_rows(self):
        r, text = self.run_game(self.ROWS, 'header', ID, '{d}/game.h')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('#define DM_GAME_MODULES {"main", "subsdk0", "subsdk1", "sdk"}', text)
        self.assertIn('#define DM_GAME_BUILD_MODULES {"' + 'a' * 32 + '", "main subsdk0 sdk"}, {"' + 'd' * 32 + '", "main subsdk0 subsdk1 sdk"}', text)

    def test_modules_of_a_rewritten_folder(self):
        r, _ = self.run_game(self.ROWS, 'modules', ID, '{d}/patched')
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'main subsdk0 subsdk1 sdk'), r.stderr)   # main's build is 1.8.0's
        r, _ = self.run_game(self.ROWS.replace('d' * 32, '2' * 32), 'modules', ID, '{d}/patched')
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'main subsdk0 subsdk1 sdk'), r.stderr)   # no row for its build: the profile's modules

    def test_modules_in_a_folder(self):
        sys.path.insert(0, str(REPO / 'dm/games'))
        import game
        with tempfile.TemporaryDirectory() as d:
            Path(d, ID).mkdir(); (Path(d, ID) / 'game.tsv').write_text(TSV.replace('modules\tmain\n', '') + self.ROWS)
            g = game.Game(Path(d, ID))
            for name in ('main', 'sdk', 'subsdk0'): Path(d, name).write_bytes(b'')
            self.assertEqual(g.modules_in(d), ['main', 'subsdk0', 'sdk'])
            self.assertEqual(g.build_modules()['a' * 32], ['main', 'subsdk0', 'sdk'])

    def test_unlisted_module_not_loaded(self):
        r, text = self.run_game(self.ROWS.replace('subsdk1=', 'subsdk2='), 'header', ID, '{d}/game.h')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('{"' + 'd' * 32 + '", "main subsdk0 sdk"}', text)


class MemMapLimit(unittest.TestCase):
    def header_text(self, rows=''):
        with tempfile.TemporaryDirectory() as d:
            Path(d, ID).mkdir()
            (Path(d, ID) / 'game.tsv').write_text(TSV + rows)
            out = Path(d, 'game.h')
            r = subprocess.run([sys.executable, str(GAME), 'header', ID, str(out)],
                               env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
            return r.returncode, out.read_text() if out.exists() else (r.stderr + r.stdout).strip()

    def test_tristate_macro_and_validation(self):
        for rows, want in (('', '-1'), ('mem_map_limit\ton\n', '1'), ('mem_map_limit\toff\n', '0')):
            rc, text = self.header_text(rows)
            self.assertEqual(rc, 0, text)
            self.assertIn(f'#define DM_GAME_MEM_MAP_LIMIT {want}', text)
        rc, out = self.header_text('mem_map_limit\tmaybe\n')
        self.assertNotEqual(rc, 0)
        self.assertIn('mem_map_limit must be on or off: maybe', out)

    def test_multi_program_header_keeps_tristate_type(self):
        other = '0400000000F0F001'
        with tempfile.TemporaryDirectory() as d:
            Path(d, ID).mkdir(); Path(d, other).mkdir()
            (Path(d, ID) / 'game.tsv').write_text(TSV + f'programs\t1={other}\n')
            (Path(d, other) / 'game.tsv').write_text(TSV.replace(ID, other) + 'mem_map_limit\toff\n')
            out = Path(d, 'game.h')
            r = subprocess.run([sys.executable, str(GAME), 'header', ID, str(out)],
                               env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            text = out.read_text()
            self.assertIn('.mem_map_limit = -1', text)
            self.assertIn('.mem_map_limit = 0', text)


class ShaderCovers(unittest.TestCase):
    BASE = ('build\tv0\t1.0.0\tmain=' + 'a' * 32 + '\n'
            'build\tv65536\t1.1.0\tmain=' + 'b' * 32 + '\n'
            'shader_versions\tv0\n')

    def test_valid_shader_covers(self):
        rc, out = header(self.BASE + 'shader_covers\tv65536\n')
        self.assertEqual((rc, out), (0, ''))

    def test_rejected_shader_covers(self):
        rc, out = header(self.BASE + 'shader_covers\tv131072\n')
        self.assertNotEqual(rc, 0)
        self.assertIn('shader_covers names unregistered build(s): v131072', out)
        rc, out = header(self.BASE + 'shader_covers\tv0\n')
        self.assertNotEqual(rc, 0)
        self.assertIn('shader_covers repeats shader_versions: v0', out)

    def test_repository_profiles_shader_coverage_keys_are_valid(self):
        sys.path.insert(0, str(REPO / 'dm/games'))
        import game
        for d in sorted((REPO / 'dm/games').iterdir()):
            if not (d / 'game.tsv').is_file(): continue
            g = game.Game(d)
            builds, sv, cov = g.builds(), g.words('shader_versions', ''), g.words('shader_covers', '')
            self.assertTrue(sv, f'{g.id}: missing shader_versions')
            for v in sv:
                self.assertIn(v, builds, f'{g.id}: shader_versions {v} is not a registered build')
            for v in cov:
                self.assertIn(v, builds, f'{g.id}: shader_covers {v} is not a registered build')
                self.assertNotIn(v, sv, f'{g.id}: shader_covers repeats shader_versions {v}')


class ShaderSbUnaligned(unittest.TestCase):
    def test_define_and_validation(self):
        texts = []
        with tempfile.TemporaryDirectory() as d:
            Path(d, ID).mkdir()
            for rows in ('', 'shader_sb_unaligned\ton\n', 'shader_sb_unaligned\toff\n', 'shader_sb_unaligned\tmaybe\n'):
                (Path(d, ID) / 'game.tsv').write_text(TSV + rows)
                out = Path(d, 'game.h')
                r = subprocess.run([sys.executable, str(GAME), 'header', ID, str(out)],
                                   env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
                texts.append((r.returncode, out.read_text() if out.exists() else '', (r.stderr + r.stdout).strip()))
        self.assertEqual([t[0] for t in texts[:3]], [0, 0, 0], texts)
        self.assertEqual([[l for l in t[1].splitlines() if l.startswith('#define DM_GAME_SB_UNALIGNED ')] for t in texts[:3]],
                         [['#define DM_GAME_SB_UNALIGNED 0'], ['#define DM_GAME_SB_UNALIGNED 1'], ['#define DM_GAME_SB_UNALIGNED 0']])
        self.assertNotEqual(texts[3][0], 0)
        self.assertIn('shader_sb_unaligned must be on or off: maybe', texts[3][2])


class RepositoryProfileTables(unittest.TestCase):
    GENERATED_SPLIT_TABLES = (
        'shader_map.tsv',
        'shader_map.tsv.conflicts.tsv',
        'shader_facts.tsv',
        'shader_pairs.tsv',
        'pso_pairs.tsv',
        'geo_pairs.tsv',
        'mesh_pairs.tsv',
        'bf_want.tsv',
    )

    def test_repository_profiles_omit_generated_shader_tables_and_plain_manifests(self):
        forbidden = (*self.GENERATED_SPLIT_TABLES, 'pso_manifest.tsv')
        found = []
        for d in sorted((REPO / 'dm/games').iterdir()):
            if not d.is_dir(): continue
            for name in forbidden:
                if (d / name).exists():
                    found.append(f'dm/games/{d.name}/{name}')
        self.assertEqual(
            found,
            [],
            'generated shader split tables belong in <id>_build/profile/<id>/ and prewarm manifests must be pso_manifest.tsv.gz: '
            + ', '.join(found),
        )


class SnowdropPools(unittest.TestCase):
    def header_text(self, rows):
        with tempfile.TemporaryDirectory() as d:
            Path(d, ID).mkdir()
            (Path(d, ID) / 'game.tsv').write_text(TSV + rows)
            out = Path(d, ID) / 'game.h'
            r = subprocess.run([sys.executable, str(GAME), 'header', ID, str(out)],
                               env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
            return r.returncode, (r.stderr + r.stdout).strip(), (out.read_text() if out.exists() else '')

    def test_default_custom_and_invalid(self):
        rc, out, text = self.header_text('')
        self.assertEqual((rc, out), (0, ''))
        self.assertIn('#define DM_GAME_SNOWDROP_LARGE 0x80000000ull', text)
        self.assertIn('#define DM_GAME_SNOWDROP_512K 0x20000000ull', text)
        self.assertIn('#define DM_GAME_SNOWDROP_64K 0x50000000ull', text)

        rc, out, text = self.header_text('snowdrop_pools\t1024\t256\t768\n')
        self.assertEqual((rc, out), (0, ''))
        self.assertIn('#define DM_GAME_SNOWDROP_LARGE 0x40000000ull', text)
        self.assertIn('#define DM_GAME_SNOWDROP_512K 0x10000000ull', text)
        self.assertIn('#define DM_GAME_SNOWDROP_64K 0x30000000ull', text)

        for bad in ('2048\t512', '2048\t512\t2048', '0\t512\t512', 'a\tb\tc'):
            rc, out, _ = self.header_text(f'snowdrop_pools\t{bad}\n')
            self.assertNotEqual(rc, 0, bad)
            self.assertIn('snowdrop_pools takes', out, bad)

    def test_the_two_mario_rabbids_profiles(self):
        sys.path.insert(0, str(REPO / 'dm/games'))
        import game
        for gid in ('0100317013770000', '010067300059A000'):
            text = game.header(game.load(gid))
            self.assertIn('#define DM_GAME_SNOWDROP_LARGE 0x80000000ull', text, gid)
            self.assertIn('#define DM_GAME_SNOWDROP_512K 0x20000000ull', text, gid)
            self.assertIn('#define DM_GAME_SNOWDROP_64K 0x50000000ull', text, gid)


if __name__ == '__main__':
    unittest.main()
