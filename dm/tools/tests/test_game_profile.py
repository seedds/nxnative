# dm/games/game.py's profile-key validation, on a synthetic profile: retired keys (pso_mtl4, pso_gpu) are ignored with a stderr notice without emitting DM_GAME_PSO_MTL4,
# and a profile without them generates its header cleanly; the game's upscaler shaders (the launcher's Game's upscaler) are the compute shaders its shader map found in an NDSR pack, under any name or container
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


def header_with_text(rows):
    """game.py header of a synthetic profile with these extra rows: (exit code, its output, generated header text)"""
    with tempfile.TemporaryDirectory() as d:
        Path(d, ID).mkdir()
        (Path(d, ID) / 'game.tsv').write_text(TSV + rows)
        out_h = Path(d, ID) / 'game.h'
        r = subprocess.run([sys.executable, str(GAME), 'header', ID, str(out_h)],
                           env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
        text = out_h.read_text() if out_h.exists() else ''
    return r.returncode, (r.stderr + r.stdout).strip(), text


def header(rows):
    """game.py header of a synthetic profile with these extra rows: (exit code, its output)"""
    rc, out, _ = header_with_text(rows)
    return rc, out


class RetiredPsoKeys(unittest.TestCase):
    def test_without_keys_no_warning_or_macro(self):
        rc, out, text = header_with_text('')
        self.assertEqual((rc, out), (0, ''))
        self.assertNotIn('DM_GAME_PSO_MTL4', text)

    def test_retired_keys_are_ignored_with_notice(self):
        for key, row in (('pso_mtl4', 'pso_mtl4\ton\n'), ('pso_gpu', 'pso_gpu\tg18p\n')):
            rc, out, text = header_with_text(row)
            self.assertEqual(rc, 0, row)
            self.assertIn(f': {key} is ignored:', out, row)
            self.assertNotIn('DM_GAME_PSO_MTL4', text, row)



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

    def test_retired_mem_map_limit_ignored_with_warning(self):
        for rows in ('mem_map_limit\ton\n', 'mem_map_limit\toff\n'):
            with tempfile.TemporaryDirectory() as d:
                Path(d, ID).mkdir()
                (Path(d, ID) / 'game.tsv').write_text(TSV + rows)
                out = Path(d, 'game.h')
                r = subprocess.run([sys.executable, str(GAME), 'header', ID, str(out)],
                                   env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn('mem_map_limit is ignored', r.stderr)
                self.assertNotIn('DM_GAME_MEM_MAP_LIMIT', out.read_text())

    def test_mem_39bit_macro_and_validation(self):
        for rows, want in (('', '0'), ('mem_39bit\ton\n', '1'), ('mem_39bit\toff\n', '0')):
            rc, text = self.header_text(rows)
            self.assertEqual(rc, 0, text)
            self.assertIn(f'#define DM_GAME_MEM_39BIT {want}', text)
        rc, out = self.header_text('mem_39bit\tmaybe\n')
        self.assertNotEqual(rc, 0)
        self.assertIn('mem_39bit must be on or off: maybe', out)

    def test_clock_poll_is_off_unless_a_profile_asks(self):
        for rows, want in (('', '0'), ('clock_poll\ton\n', '1'), ('clock_poll\toff\n', '0')):
            rc, text = self.header_text(rows)
            self.assertEqual(rc, 0, text)
            self.assertIn(f'#define DM_GAME_CLOCK_POLL {want}', text)
        rc, out = self.header_text('clock_poll\tmaybe\n')
        self.assertNotEqual(rc, 0)
        self.assertIn('clock_poll must be on or off: maybe', out)

    def test_multi_program_header_keeps_scalar_fields(self):
        other = '0400000000F0F001'
        with tempfile.TemporaryDirectory() as d:
            Path(d, ID).mkdir(); Path(d, other).mkdir()
            (Path(d, ID) / 'game.tsv').write_text(TSV + f'programs\t1={other}\n')
            (Path(d, other) / 'game.tsv').write_text(TSV.replace(ID, other) + 'mem_39bit\ton\n')
            out = Path(d, 'game.h')
            r = subprocess.run([sys.executable, str(GAME), 'header', ID, str(out)],
                               env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            text = out.read_text()
            self.assertIn('.mem_39bit = 0', text)
            self.assertIn('.mem_39bit = 1', text)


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


class GamesDirParsing(unittest.TestCase):
    def test_plain_json_and_single_colon_directory(self):
        sys.path.insert(0, str(REPO / 'dm/games'))
        import game
        sep = os.pathsep
        self.assertEqual(game.parse_games_dir(''), [])
        self.assertEqual(game.parse_games_dir(f'/a{sep}/b'), [Path('/a'), Path('/b')])
        self.assertEqual(game.join_games_dir(['/a', '', '/b', '/a']), f'/a{sep}/b')
        colon = f'/tmp/Tomb Raider IV{sep}V{sep}VI/profile'
        joined = game.join_games_dir([colon, '/other'])
        self.assertTrue(joined.startswith('['), joined)
        self.assertEqual(game.parse_games_dir(joined), [Path(colon), Path('/other')])
        bracket = '[custom]/profile'
        self.assertEqual(game.parse_games_dir(game.join_games_dir([bracket])), [Path(bracket)])
        self.assertEqual(game.parse_games_dir(bracket), [Path(bracket)])   # malformed JSON falls back to plain path
        with tempfile.TemporaryDirectory() as d:
            odd = Path(d) / f'Tomb Raider IV{sep}V{sep}VI' / 'profile'
            (odd / ID).mkdir(parents=True)
            (odd / ID / 'game.tsv').write_text(TSV)
            # Both a direct single-folder export (bring-up recipe) and a JSON-encoded list resolve cleanly.
            for env_val in (str(odd), game.join_games_dir([odd, Path(d) / 'other'])):
                with self.subTest(env_val=env_val):
                    r = subprocess.run([sys.executable, str(GAME), 'dir', ID],
                                       env={**os.environ, 'DM_GAMES_DIR': env_val}, capture_output=True, text=True)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(Path(r.stdout.strip()).resolve(), (odd / ID).resolve())


class RuntimeProfileTsv(unittest.TestCase):
    def test_single_and_multi_program_profile_tsv(self):
        with tempfile.TemporaryDirectory() as d:
            p0, p1 = '0100000000000010', '0100000000000011'
            (Path(d) / p0).mkdir(); (Path(d) / p1).mkdir()
            (Path(d) / p0 / 'game.tsv').write_text(
                TSV + f'programs\t1={p1}\nshared_font\tttf\n'
                f'build\tv0\t1.0.0\tmain={"a" * 32}\n')
            (Path(d) / p1 / 'game.tsv').write_text(
                TSV.replace(ID, p1).replace('Test Game', 'Program One') + 'device_api\t53.313\n')
            out = Path(d) / 'game_profile.tsv'
            r = subprocess.run([sys.executable, str(GAME), 'profile', p0, str(out)],
                               env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            text = out.read_text()
            self.assertIn('[program 0]\n', text)
            self.assertIn(f'id\t{p0}\n', text)
            self.assertIn(f'title_id\t{ID}\n', text)
            self.assertIn('shared_font_ttf\t1\n', text)
            self.assertIn(f'display_version\t{"a" * 32}\t1.0.0\n', text)
            self.assertIn('[program 1]\n', text)
            self.assertIn(f'id\t{p1}\n', text)
            self.assertIn(f'title_id\t{p1}\n', text)
            self.assertIn('nvn_api_major\t53\n', text)
            self.assertIn('nvn_api_minor\t313\n', text)
            # Re-running keeps the file mtime untouched when unchanged.
            mtime = out.stat().st_mtime_ns
            r2 = subprocess.run([sys.executable, str(GAME), 'profile', p0, str(out)],
                                env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertEqual(out.stat().st_mtime_ns, mtime)

    def test_derived_alias_carries_three_distinct_identities_to_tsv_and_launcher_json(self):
        sys.path.insert(0, str(REPO / 'dm/games'))
        import settings
        with tempfile.TemporaryDirectory() as d:
            prof_id = '01005CA01580E000'
            app_tid = '010066E01650A000'
            prog_id = '010066E01650A001'
            (Path(d) / prof_id).mkdir()
            (Path(d) / prof_id / 'game.tsv').write_text(
                f'title_id\t{app_tid.lower()}\n'
                f'program_id\t{prog_id.lower()}\n'
                'name\tPersona 5 Royal (Asia)\n'
                'modules\tmain sdk\n'
                'romfs_marker\tALL_ASIA.CPK\n'
                'mem_reserve\t0x100000\nmem_alias\t0x100000\nmem_stack\t0x100000\napp_pool\t0x100000\n'
                'fps_target\t60\nop_mode\thandheld\n')
            out = Path(d) / 'game_profile.tsv'
            r = subprocess.run([sys.executable, str(GAME), 'profile', prof_id, str(out)],
                               env={**os.environ, 'DM_GAMES_DIR': d, 'DM_GAMES_FIRST': '1'}, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            text = out.read_text()
            self.assertIn(f'id\t{prof_id}\n', text)
            self.assertIn(f'title_id\t{app_tid}\n', text)
            self.assertIn(f'program_id\t0x{prog_id}\n', text)
            # settings.py reads directly from game.resolve_profile and emits title_id as launcher.json's "game".
            old_dir, old_first = os.environ.get('DM_GAMES_DIR'), os.environ.get('DM_GAMES_FIRST')
            try:
                os.environ['DM_GAMES_DIR'] = d
                os.environ['DM_GAMES_FIRST'] = '1'
                built = settings.build(prof_id, d, Path(d) / 'control.nacp')
            finally:
                if old_dir is None: os.environ.pop('DM_GAMES_DIR', None)
                else: os.environ['DM_GAMES_DIR'] = old_dir
                if old_first is None: os.environ.pop('DM_GAMES_FIRST', None)
                else: os.environ['DM_GAMES_FIRST'] = old_first
            self.assertEqual(built['game'], app_tid)
            rows = {s['env']: s for s in built['settings']}
            self.assertEqual(rows['DM_FPS_TARGET']['default'], '60')
            self.assertEqual(rows['DM_OPMODE']['default'], '0')

    def test_invalid_identity_fields_rejected(self):
        for bad_row, field in (('title_id\tNOT_HEX\n', 'title_id'),
                               ('program_id\t1234\n', 'program_id')):
            with tempfile.TemporaryDirectory() as d:
                Path(d, ID).mkdir()
                base = '\n'.join(ln for ln in TSV.splitlines() if not ln.startswith(field + '\t')) + '\n'
                (Path(d, ID) / 'game.tsv').write_text(base + bad_row)
                r = subprocess.run([sys.executable, str(GAME), 'profile', ID, str(Path(d) / 'out.tsv')],
                                   env={**os.environ, 'DM_GAMES_DIR': d}, capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0, bad_row)
                self.assertIn(field, r.stderr + r.stdout)


if __name__ == '__main__':
    unittest.main()
