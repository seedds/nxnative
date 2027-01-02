import gzip
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = Path('scripts/merge_prewarm_seeds.py')
TITLE = '0100000000000000'
VERTEX = '0000000000000001_b'
COMPUTE = '0000000000000002_b'
MESH = '0000000000000003_b'
TASK = '0000000000000004_b'
GEOMETRY = '0000000000000005_b'
SECOND_VERTEX = '0000000000000006_b'
UPDATE_COMPUTE = '0000000000000007_b'
UPDATE_BUILD = 'a' * 32


def key(shader, stage=0, fragment='', fs_stage=1, cfmt0=0, dfmt=0, sfmt=0, *, cfmt=None, merged=0, fz=0, fz_kind=0, fbmask=0, sparse=0, sb_checked=0):
    # Shader names in the vertex and optional fragment slots of pso_skey, with optional attachment formats and tile-read metadata.
    body = bytearray(462)
    # pso_skey layout: header (50 bytes before body): body[0]=merged, body[1]=fz, body[2]=fz_desc.kind, body[3]=fz_desc.fbmask,
    # then 54 bytes to k.cfmt[0] (offset 104), 86 to dfmt (136), 90 to sfmt (140), 455 to k.sb_checked (505), 460 to k.sparse (510).
    body[0], body[1], body[2], body[3] = merged, fz, fz_kind, fbmask
    formats = list(cfmt) if cfmt is not None else [cfmt0]
    for index, fmt in enumerate(formats):
        body[54 + index * 4:58 + index * 4] = fmt.to_bytes(4, 'little')
    body[86:90] = dfmt.to_bytes(4, 'little')
    body[90:94] = sfmt.to_bytes(4, 'little')
    body[455], body[460] = sb_checked, sparse
    return (shader.encode().ljust(24, b'\0') + fragment.encode().ljust(24, b'\0')
            + bytes([stage, fs_stage if fragment else 0]) + bytes(body)).hex()


@unittest.skipUnless(shutil.which('clang'), 'the host parser needs clang')
class ImportSeeds(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / 'repo'
        self.inbox = self.root / 'inbox'
        self.inbox.mkdir()
        for path in (SCRIPT, Path('dm/games/game.py'), Path('dm/tools/prewarm_skey.c'), Path('dm/tools/nacp.py'),
                     Path('dm/gfx/tools/dmsh_chain.py')):
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / path, target)
        shutil.copytree(REPO / 'dm/gfx/nvn', self.repo / 'dm/gfx/nvn',
                        ignore=shutil.ignore_patterns('*.m', '*.c', '*.inc'))
        profile = self.repo / 'dm/games' / TITLE
        profile.mkdir()
        (profile / 'game.tsv').write_text(
            f'title_id\t{TITLE}\nname\tExample Game\nbuild\tv0\t1.0.0\n'
            f'build\tv65536\t1.0.1\tmain={UPDATE_BUILD}\n'
            'build\tv131072\t1.0.2 b723\npackage\tv0\nshader_versions\tv0\nshader_covers\tv131072\n')
        (profile / 'shader_map.tsv').write_text(''.join(
            f'shaders\t{index}\t{stage}\t{shader[:-2]}\n'
            for index, (stage, shader) in enumerate([('vertex', VERTEX), ('compute', COMPUTE),
                                                     ('mesh', MESH), ('task', TASK), ('geometry', GEOMETRY),
                                                     ('vertex', SECOND_VERTEX)])))
        self.manifest = profile / 'pso_manifest.tsv.gz'
        self.original = f'# Original header\nR\t{key(VERTEX)}\n'
        self.manifest.write_bytes(gzip.compress(self.original.encode('utf-8'), compresslevel=6, mtime=0))
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull, PYTHONDONTWRITEBYTECODE='1')
        self.env.pop('DM_GAMES_DIR', None)

    def read_manifest(self, path=None):
        data = (path or self.manifest).read_bytes()
        return (gzip.decompress(data) if data.startswith(b'\x1f\x8b') else data).decode('utf-8')

    def add_local_profile(self, display='?', build=UPDATE_BUILD):
        root = self.root / 'local profiles'
        profile = root / TITLE
        profile.mkdir(parents=True, exist_ok=True)
        (profile / 'game.tsv').write_text(f'title_id\t{TITLE}\nbuild\tv65536\t{display}\tmain={build}\n'
                                          'package\tv65536\nshader_versions\tv65536\n')
        (profile / 'shader_map.tsv').write_text(f'cs.bin\t0\tcompute\t{UPDATE_COMPUTE[:-2]}\n')
        self.env['DM_GAMES_DIR'] = str(root)
        return profile

    def upload(self, *rows, title=TITLE, version='1.0.0', corrupt=False, filtered=True, header='# prewarm-filtered-v2'):
        lines = (header, *rows) if filtered else rows
        data = ('\n'.join(lines) + '\n').encode()
        digest = '0' * 64 if corrupt else hashlib.sha256(data).hexdigest()
        path = self.inbox / f'{title}--{version}--{digest}.tsv'
        path.write_bytes(data)
        return path

    def run_import(self, *flags, check=True):
        return subprocess.run([sys.executable, self.repo / SCRIPT, self.inbox, *flags], env=self.env,
                              text=True, capture_output=True, check=check)

    def git(self, *args, cwd=None):
        return subprocess.run(['git', '-c', 'user.name=seedds', '-c', 'user.email=seedds@gmail.com', *args],
                              cwd=cwd or self.repo, env=self.env, text=True, capture_output=True, check=True).stdout.strip()

    def init_origin(self):
        bare = self.root / 'origin.git'
        self.git('init', '--bare', '--initial-branch=main', str(bare))
        self.git('init', '--initial-branch=main')
        self.git('add', '.')
        self.git('commit', '-m', 'initial profile')
        self.git('remote', 'add', 'origin', str(bare))
        self.git('push', 'origin', 'HEAD:main')
        return bare

    def test_preview_and_apply_deduplicate_and_validate(self):
        shader = f'S\t{COMPUTE}\t5'
        mesh = f'M\t{TASK}\t{key(MESH, 7)}'
        compute = f'C\t{COMPUTE}'
        self.upload(f'R\t{key(VERTEX)[:-16]}', shader, mesh, f'M\t{TASK}\t{key(MESH, 4)}', compute,
                    f'C\t{"0" * 16}_b', f'S\t{VERTEX}\t1', f'G\t{VERTEX[:-2]}\t{COMPUTE[:-2]}',
                    f'G\t{VERTEX[:-2]}\t{"0" * 16}', 'R\t00',
                    version='1.0.1')
        self.upload(f'S\t{VERTEX}\t0', corrupt=True)
        self.upload(compute, title='0100000000000800')
        preview = self.run_import().stdout
        for expected in ('2 added', '2 duplicate', '2 ignored S', 'invalid pipeline', '2 missing shader',
                         'stage mismatch', 'no matching version map', 'SHA-256 mismatch',
                         'invalid application title ID', 'Preview'):
            self.assertIn(expected, preview)
        self.assertEqual(self.read_manifest(), self.original)
        self.run_import('--apply')
        self.assertEqual(self.read_manifest(), self.original + '# Inbox captures from 1.0.1.\n'
                         + '\n'.join([mesh, compute]) + '\n')
        self.assertIn('No manifest updates.', self.run_import('--apply').stdout)
        self.assertEqual(len(list(self.inbox.glob('*.tsv'))), 3)

    def test_legacy_s_rows_are_ignored_and_captures_clean_up(self):
        s_only = self.upload(f'S\t{VERTEX}\t0', f'S\t{COMPUTE}\t5')
        mixed = self.upload(f'S\t{VERTEX}\t0', f'C\t{COMPUTE}')
        applied = self.run_import('--apply').stdout
        self.assertIn('2 ignored S', applied)
        self.assertIn('1 added, 1 ignored S', applied)
        self.assertIn('Deleted 2 inbox capture(s).', applied)
        self.assertFalse(s_only.exists())
        self.assertFalse(mixed.exists())
        text = self.read_manifest()
        self.assertNotIn('S\t', text)
        self.assertIn(f'C\t{COMPUTE}\n', text)

    def test_geometry_adds_valid_new_pairs_once_and_keeps_stage_mismatches(self):
        vertex, geometry = VERTEX[:-2], GEOMETRY[:-2]
        pair = f'G\t{vertex}\t{geometry}'
        capture = self.upload(pair, pair)
        wrong_stage = self.upload(f'G\t{vertex}\t{COMPUTE[:-2]}')

        preview = self.run_import().stdout
        self.assertIn('1 added, 1 duplicate', preview)
        self.assertIn('1 stage mismatch', preview)
        self.assertIn(f'Next shader build: mesh pair {vertex} {geometry}', preview)
        self.assertIn('1 inbox capture(s) would be deleted', preview)
        self.assertEqual(self.read_manifest(), self.original)

        self.assertIn('Deleted 1 inbox capture(s).', self.run_import('--apply').stdout)
        self.assertFalse(capture.exists())
        self.assertTrue(wrong_stage.is_file())
        self.assertEqual(self.read_manifest(), self.original + f'# Inbox captures from 1.0.0.\n{pair}\n')

        capture = self.upload(pair)
        self.assertIn('No manifest updates.', self.run_import('--apply').stdout)
        self.assertFalse(capture.exists())

    def test_geometry_pairs_in_build_tables_need_no_manifest_rows(self):
        generated = f'{VERTEX[:-2]}\t{GEOMETRY[:-2]}'
        manual = f'{SECOND_VERTEX[:-2]}\t{GEOMETRY[:-2]}'
        self.manifest.with_name('geo_pairs.tsv').write_text(f'# Generated table\n{generated}\n')
        self.manifest.with_name('geo_mesh.tsv').write_text(f'# Manually requested pairs\n{manual}\n')
        capture = self.upload(f'G\t{generated}', f'G\t{manual}')

        applied = self.run_import('--apply').stdout
        self.assertIn('2 duplicate', applied)
        self.assertIn('No manifest updates.', applied)
        self.assertIn('Deleted 1 inbox capture(s).', applied)
        self.assertFalse(capture.exists())
        self.assertEqual(self.read_manifest(), self.original)

    def test_apply_deletes_fully_imported_captures_including_duplicate_only(self):
        seed = f'C\t{COMPUTE}'
        capture = self.upload(seed)
        self.assertIn('1 inbox capture(s) would be deleted', self.run_import().stdout)
        self.assertTrue(capture.is_file())
        self.assertIn('Deleted 1 inbox capture(s).', self.run_import('--apply').stdout)
        self.assertFalse(capture.exists())
        imported = self.read_manifest()
        self.assertIn(seed, imported)

        self.upload(seed)
        retry = self.run_import('--apply').stdout
        self.assertIn('No manifest updates.', retry)
        self.assertIn('Deleted 1 inbox capture(s).', retry)
        self.assertFalse(capture.exists())
        self.assertEqual(self.read_manifest(), imported)

    def test_apply_keeps_captures_with_missing_shaders_even_without_additions(self):
        missing = f'C\t{"0" * 16}_b'
        captures = (self.upload(missing), self.upload(f'R\t{key(VERTEX)}', missing))

        self.assertNotIn('would be deleted', self.run_import().stdout)
        result = self.run_import('--apply').stdout
        self.assertIn('1 duplicate, 1 missing shader', result)
        self.assertIn('No manifest updates.', result)
        self.assertTrue(all(capture.is_file() for capture in captures))
        self.assertEqual(self.read_manifest(), self.original)

    def test_apply_retries_missing_rows_after_the_shader_map_gains_the_key(self):
        seed = f'C\t{COMPUTE}'
        shader = '0' * 16
        missing = f'C\t{shader}_b'
        capture = self.upload(seed, missing, version='1.0.1')
        original_capture = capture.read_bytes()

        self.run_import('--apply')
        partial = self.original + f'# Inbox captures from 1.0.1.\n{seed}\n'
        self.assertEqual(self.read_manifest(), partial)

        self.assertIn('No manifest updates.', self.run_import('--apply').stdout)
        self.assertEqual(capture.read_bytes(), original_capture)
        self.assertEqual(self.read_manifest(), partial)

        with self.manifest.with_name('shader_map.tsv').open('a') as shader_map:
            shader_map.write(f'shaders\t6\tcompute\t{shader}\n')
        result = self.run_import('--apply').stdout
        self.assertIn('1 added, 1 duplicate', result)
        self.assertIn('Deleted 1 inbox capture(s).', result)
        self.assertFalse(capture.exists())
        self.assertEqual(self.read_manifest(), partial + f'# Inbox captures from 1.0.1.\n{missing}\n')

    def test_unavailable_version_keeps_unresolved_capture_until_matching_map_is_available(self):
        shared = f'C\t{COMPUTE}'
        update = f'C\t{UPDATE_COMPUTE}'
        capture = self.upload(f'R\t{key(VERTEX)}', shared, update, version='1.0.1')

        applied = self.run_import('--apply').stdout
        self.assertIn('1 added, 1 duplicate, 1 missing shader', applied)
        self.assertTrue(capture.is_file())
        self.assertIn(shared, self.read_manifest())
        self.assertNotIn(update, self.read_manifest())

        self.add_local_profile(display='1.0.1', build='b' * 32)
        retry = self.run_import('--apply').stdout
        self.assertIn('no matching version map', retry)
        self.assertIn('2 duplicate, 1 missing shader', retry)
        self.assertTrue(capture.is_file())

        local = self.add_local_profile()
        applied = self.run_import('--apply').stdout
        self.assertIn('1 added, 2 duplicate', applied)
        self.assertFalse(capture.exists())
        self.assertIn(update, self.read_manifest())
        self.assertFalse((local / 'pso_manifest.tsv').exists())
        self.assertFalse((local / 'pso_manifest.tsv.gz').exists())

    def test_mixed_versions_use_their_own_shader_coverage(self):
        self.add_local_profile()
        base = self.upload(f'C\t{COMPUTE}', f'C\t{UPDATE_COMPUTE}')
        update = self.upload(f'C\t{UPDATE_COMPUTE}', version='1.0.1')
        covered = self.upload(f'R\t{key(SECOND_VERTEX)}', version='1.0.2')

        applied = self.run_import('--apply').stdout
        self.assertIn(f'{base.name}: 1 added, 1 missing shader', applied)
        self.assertIn(f'{update.name}: 1 added', applied)
        self.assertIn(f'{covered.name}: 1 added', applied)
        self.assertFalse(update.exists())
        self.assertFalse(covered.exists())
        self.assertTrue(base.exists())

    def test_generated_geometry_pairs_follow_the_capture_version(self):
        local = self.add_local_profile()
        shutil.copyfile(self.manifest.with_name('shader_map.tsv'), local / 'shader_map.tsv')
        base_pair = f'{VERTEX[:-2]}\t{GEOMETRY[:-2]}'
        update_pair = f'{SECOND_VERTEX[:-2]}\t{GEOMETRY[:-2]}'
        self.manifest.with_name('geo_pairs.tsv').write_text(base_pair + '\n')
        (local / 'geo_pairs.tsv').write_text(update_pair + '\n')
        capture = self.upload(f'G\t{base_pair}', f'G\t{update_pair}', version='1.0.1')

        applied = self.run_import('--apply').stdout
        self.assertIn('1 added, 1 duplicate', applied)
        self.assertIn(f'G\t{base_pair}', self.read_manifest())
        self.assertNotIn(f'G\t{update_pair}', self.read_manifest())
        self.assertFalse(capture.exists())

    def test_push_lands_one_commit_for_all_games_without_including_local_commits(self):
        other_title = '0100000000000001'
        other_profile = self.manifest.parent.with_name(other_title)
        other_profile.mkdir()
        other_profile.joinpath('game.tsv').write_text(
            f'title_id\t{other_title}\nname\tAnother Game\nbuild\tv0\t1.0.0\npackage\tv0\n')
        shutil.copyfile(self.manifest.with_name('shader_map.tsv'), other_profile / 'shader_map.tsv')
        other_manifest = other_profile / 'pso_manifest.tsv.gz'
        bare = self.init_origin()
        peer = self.root / 'peer'
        self.git('clone', str(bare), str(peer))
        self.git('commit', '--allow-empty', '-m', 'upstream update', cwd=peer)
        upstream = self.git('rev-parse', 'HEAD', cwd=peer)
        self.git('push', 'origin', 'HEAD:main', cwd=peer)

        imported = self.upload(f'C\t{COMPUTE}')
        other_capture = self.upload(f'R\t{key(SECOND_VERTEX)}', title=other_title)
        self.run_import('--push')
        self.assertFalse(imported.exists())
        self.assertFalse(other_capture.exists())
        self.assertEqual(self.git('rev-parse', 'HEAD^'), upstream)
        landed = self.git('rev-parse', 'HEAD')
        self.assertEqual(self.git('rev-parse', 'refs/heads/main', cwd=bare), landed)
        self.assertEqual(set(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD').splitlines()),
                         {manifest.relative_to(self.repo).as_posix() for manifest in (self.manifest, other_manifest)})
        def git_show_gz(rel):
            raw = subprocess.run(['git', 'show', f'HEAD:{rel}'], cwd=self.repo, env=self.env, capture_output=True, check=True).stdout
            return gzip.decompress(raw).decode('utf-8')
        self.assertIn(f'C\t{COMPUTE}', git_show_gz(self.manifest.relative_to(self.repo).as_posix()))
        self.assertIn(f'R\t{key(SECOND_VERTEX)}', git_show_gz(other_manifest.relative_to(self.repo).as_posix()))

        self.git('commit', '--allow-empty', '-m', 'local change')
        pending = self.upload(f'R\t{key(SECOND_VERTEX)}')
        result = self.run_import('--push', check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('local commits', result.stderr)
        self.assertEqual(self.git('rev-parse', 'refs/heads/main', cwd=bare), landed)
        self.assertNotIn(f'R\t{key(SECOND_VERTEX)}', self.read_manifest())
        self.assertTrue(pending.is_file())

    def test_migrates_legacy_plain_manifest_to_gzip_on_push(self):
        legacy = self.manifest.with_name('pso_manifest.tsv')
        self.manifest.unlink()
        legacy.write_text(self.original)
        bare = self.init_origin()
        capture = self.upload(f'C\t{COMPUTE}')
        self.run_import('--push')
        self.assertFalse(capture.exists())
        self.assertFalse(legacy.exists())
        self.assertTrue(self.manifest.is_file())
        self.assertIn(f'C\t{COMPUTE}', self.read_manifest())
        self.assertEqual(set(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD').splitlines()),
                         {p.relative_to(self.repo).as_posix() for p in (self.manifest, legacy)})
        self.assertEqual(self.git('rev-parse', 'refs/heads/main', cwd=bare), self.git('rev-parse', 'HEAD'))

    def test_unfiltered_inbox_capture_is_rejected(self):
        unfiltered = self.upload(f'C\t{COMPUTE}', filtered=False)
        empty_filtered = self.upload()
        applied = self.run_import('--apply').stdout
        self.assertIn('expected filtered inbox header (# prewarm-filtered-v1 or # prewarm-filtered-v2)', applied)
        self.assertIn('empty filtered inbox capture', applied)
        self.assertIn('No manifest updates.', applied)
        self.assertTrue(unfiltered.is_file())
        self.assertTrue(empty_filtered.is_file())
        self.assertEqual(self.read_manifest(), self.original)

    def test_v1_and_v2_filtered_captures_both_import(self):
        v1 = self.upload(f'C\t{COMPUTE}', header='# prewarm-filtered-v1')
        render = f'R\t{key(SECOND_VERTEX)}'
        v2 = self.upload(render, header='# prewarm-filtered-v2')
        self.run_import('--apply')
        self.assertFalse(v1.exists())
        self.assertFalse(v2.exists())
        manifest = self.read_manifest()
        self.assertIn(f'C\t{COMPUTE}\n', manifest)
        self.assertIn(f'{render}\n', manifest)

    def test_without_shader_map_imports_filtered_capture_and_rejects_sw2_mesh_on_sw1(self):
        self.manifest.with_name('shader_map.tsv').unlink()
        seed = f'C\t{COMPUTE}'
        reader = f'R\t{key(GEOMETRY[:-2] + "_bgv")}'
        mesh = f'M\t{TASK}\t{key(MESH, 4)}'
        ok_capture = self.upload(f'S\t{VERTEX}\t0', seed, reader)
        bad_mesh_capture = self.upload(mesh)
        bad_format_capture = self.upload('R\t00')

        sw2_title = '0400000000000001'
        sw2_profile = self.manifest.parent.with_name(sw2_title)
        sw2_profile.mkdir()
        (sw2_profile / 'game.tsv').write_text(f'title_id\t{sw2_title}\nname\tSwitch 2 Game\nbuild\tv0\t1.0.0\npackage\tv0\n')
        sw2_capture = self.upload(mesh, title=sw2_title)

        applied = self.run_import('--apply').stdout
        self.assertIn('no shader map available, client-filtered format check only', applied)
        self.assertIn('2 added, 1 ignored S', applied)
        self.assertIn('1 stage mismatch', applied)
        self.assertIn('1 invalid pipeline', applied)
        self.assertIn('Deleted 2 inbox capture(s).', applied)
        self.assertFalse(ok_capture.exists())
        self.assertFalse(sw2_capture.exists())
        self.assertTrue(bad_mesh_capture.is_file())
        self.assertTrue(bad_format_capture.is_file())
        text = self.read_manifest()
        self.assertIn(seed + '\n', text)
        self.assertIn(reader + '\n', text)
        self.assertNotIn(mesh, text)
        self.assertIn(mesh + '\n', self.read_manifest(sw2_profile / 'pso_manifest.tsv.gz'))

    def test_games_dir_discovers_build_profiles_and_validates_fallback_version(self):
        self.manifest.with_name('shader_map.tsv').unlink()
        games_dir = self.root / 'nsp_collection'
        profile = games_dir / f'Example Game [{TITLE}]' / f'{TITLE}_build' / 'profile' / TITLE
        profile.mkdir(parents=True)
        (profile / 'game.tsv').write_text(
            f'title_id\t{TITLE}\nbuild\tv65536\t1.0.1\tmain={UPDATE_BUILD}\npackage\tv65536\nshader_versions\tv65536\n')
        (profile / 'shader_map.tsv').write_text(
            f'cs.bin\t0\tcompute\t{UPDATE_COMPUTE[:-2]}\nvs.bin\t0\tvertex\t{SECOND_VERTEX[:-2]}\n')
        valid = f'C\t{UPDATE_COMPUTE}'
        foreign = f'C\t{"e" * 16}_b'
        capture = self.upload(valid, foreign, version='1.0.9')

        applied = self.run_import('--games-dir', str(games_dir), '--apply').stdout
        self.assertIn('no matching version map, using available shader map', applied)
        self.assertIn('1 added, 1 missing shader', applied)
        self.assertTrue(capture.is_file())
        self.assertIn(valid + '\n', self.read_manifest())
        self.assertNotIn(foreign, self.read_manifest())

    def test_prune_removes_foreign_invalid_duplicate_and_s_rows_and_drops_empty_inbox_headers(self):
        self.manifest.with_name('shader_map.tsv').unlink()
        games_dir = self.root / 'builds'
        local = games_dir / 'Example' / f'{TITLE}_build' / 'profile' / TITLE
        local.mkdir(parents=True)
        (local / 'game.tsv').write_text(
            f'title_id\t{TITLE}\nbuild\tv0\t1.0.0\npackage\tv0\nshader_versions\tv0\n')
        (local / 'shader_map.tsv').write_text(
            f's.bin\t0\tvertex\t{VERTEX[:-2]}\ns.bin\t1\tcompute\t{COMPUTE[:-2]}\n')
        # Add a second profile with no local shader map to verify --prune leaves it untouched.
        other_title = '0100000000000001'
        other = self.manifest.parent.with_name(other_title)
        other.mkdir()
        (other / 'game.tsv').write_text(f'title_id\t{other_title}\nname\tOther Game\nbuild\tv0\t1.0.0\npackage\tv0\n')
        other_content = f'# Other\nC\t{"f" * 16}_b\n'
        (other / 'pso_manifest.tsv.gz').write_bytes(gzip.compress(other_content.encode('utf-8'), compresslevel=6, mtime=0))

        contaminated = (
            '# Original header\n'
            f'R\t{key(VERTEX)}\n'
            f'S\t{VERTEX}\t0\n'
            '# Inbox captures from 1.0.0.\n'
            f'C\t{"f" * 16}_b\n'
            f'M\t{TASK}\t{key(MESH, 4)}\n'
            '# Inbox captures from 1.0.1.\n'
            f'C\t{COMPUTE}\n'
            f'C\t{COMPUTE}\n'
            f'C\t{VERTEX}\n'
            f'R\t{key(VERTEX, cfmt0=252)}\n'
        )
        self.manifest.write_bytes(gzip.compress(contaminated.encode('utf-8'), compresslevel=6, mtime=0))

        preview = subprocess.run(
            [sys.executable, self.repo / SCRIPT, '--prune', '--games-dir', str(games_dir)],
            env=self.env, text=True, capture_output=True, check=True,
        ).stdout
        self.assertIn('kept 2, removed 6', preview)
        self.assertIn('1 skipped without a shader map', preview)
        self.assertIn('Preview: 1 manifest(s) would change.', preview)
        self.assertEqual(self.read_manifest(), contaminated)

        applied = subprocess.run(
            [sys.executable, self.repo / SCRIPT, '--prune', '--games-dir', str(games_dir), '--apply'],
            env=self.env, text=True, capture_output=True, check=True,
        ).stdout
        self.assertIn('Updated 1 manifest(s).', applied)
        expected = (
            '# Original header\n'
            f'R\t{key(VERTEX)}\n'
            '# Inbox captures from 1.0.1.\n'
            f'C\t{COMPUTE}\n'
        )
        self.assertEqual(self.read_manifest(), expected)
        self.assertEqual(self.read_manifest(other / 'pso_manifest.tsv.gz'), other_content)

        again = subprocess.run(
            [sys.executable, self.repo / SCRIPT, '--prune', '--games-dir', str(games_dir), '--apply'],
            env=self.env, text=True, capture_output=True, check=True,
        ).stdout
        self.assertIn('No manifest updates.', again)

    def test_geometry_reader_bgv_pipelines_validate_and_deduplicate(self):
        bgv = GEOMETRY[:-2] + '_bgv'
        pixel = '0000000000000008_b'
        with self.manifest.with_name('shader_map.tsv').open('a') as shader_map:
            shader_map.write(f'shaders\t6\tpixel\t{pixel[:-2]}\n')
        valid = f'R\t{key(bgv, 0, pixel, 1)}'
        valid_capture = self.upload(valid, valid)
        applied = self.run_import('--apply').stdout
        self.assertIn('1 added, 1 duplicate', applied)
        self.assertIn('Deleted 1 inbox capture(s).', applied)
        self.assertFalse(valid_capture.exists())
        self.assertIn(valid + '\n', self.read_manifest())

        # Re-importing the same _bgv pipeline deduplicates against the manifest and cleans up.
        dup_capture = self.upload(valid)
        retry = self.run_import('--apply').stdout
        self.assertIn('1 duplicate', retry)
        self.assertIn('Deleted 1 inbox capture(s).', retry)
        self.assertFalse(dup_capture.exists())

        # Reject missing base key, non-geometry base key, non-zero stage, fragment _bgv, and mesh _bgv.
        bad_capture = self.upload(
            f'R\t{key("0" * 16 + "_bgv", 0, pixel, 1)}',
            f'R\t{key(VERTEX[:-2] + "_bgv", 0, pixel, 1)}',
            f'R\t{key(bgv, 2, pixel, 1)}',
            f'R\t{key(VERTEX, 0, bgv, 1)}',
            f'M\t-\t{key(bgv, 4, pixel, 1)}',
        )
        rejected = self.run_import('--apply').stdout
        self.assertIn('3 invalid pipeline, 1 missing shader, 1 stage mismatch', rejected)
        self.assertTrue(bad_capture.is_file())

    def test_rejects_non_color_renderable_and_invalid_attachment_formats(self):
        good = f'R\t{key(SECOND_VERTEX, cfmt0=55, dfmt=252)}'
        good_fz_flt = f'R\t{key(SECOND_VERTEX, cfmt=(92, 92, 10, 53), merged=1, fz=1, fz_kind=1, fbmask=0x4)}'
        bad_fz_int = f'R\t{key(SECOND_VERTEX, cfmt=(92, 92, 10, 53), merged=1, fz=1, fz_kind=1, fbmask=0xc)}'
        bad_capture = self.upload(
            good,
            good_fz_flt,
            bad_fz_int,                                 # R32Uint read from the tile as float (#3741)
            f'R\t{key(SECOND_VERTEX, cfmt0=252)}',      # Depth32Float in colour slot 0 (#3462)
            f'R\t{key(SECOND_VERTEX, cfmt0=130)}',      # BC1 in colour slot 0
            f'R\t{key(SECOND_VERTEX, dfmt=70)}',        # RGBA8Unorm in depth slot
            f'R\t{key(SECOND_VERTEX, dfmt=250, sfmt=260)}',  # conflicting depth/stencil
            f'M\t{TASK}\t{key(MESH, 4, cfmt0=252)}',    # Depth32Float in mesh colour slot 0
        )
        applied = self.run_import('--apply').stdout
        self.assertIn('2 added, 6 invalid pipeline', applied)
        text = self.read_manifest()
        self.assertIn(good + '\n', text)
        self.assertIn(good_fz_flt + '\n', text)
        self.assertNotIn(bad_fz_int, text)
        self.assertNotIn(key(SECOND_VERTEX, cfmt0=252), text)
        self.assertTrue(bad_capture.is_file())

    def test_rejects_nonzero_padding_and_deduplicates_dirty_blend_pad(self):
        # pso_key starts at offset 88 in pso_skey: sb_checked is at byte 505, pso_pad at 506..507, sparse at 510, bias_clamp (0..3 for R, 0 for M) at 511, skey alignment pad at 86..87.
        # blend_en is at k+60 (offset 148), blend[0] is at k+72 (offset 160..167, upper 17 bits 47..63 are pad).
        def mutate(hex_key, offset, data):
            raw = bytearray.fromhex(hex_key)
            raw[offset:offset + len(data)] = data
            return raw.hex()

        clean_r = key(SECOND_VERTEX, cfmt0=80)
        clean_r = mutate(clean_r, 148, (1).to_bytes(4, 'little'))
        clean_r = mutate(clean_r, 160, (0x0000000486021828).to_bytes(8, 'little'))
        dirty_blend_r = mutate(clean_r, 160, (0x48d2800486021828).to_bytes(8, 'little'))
        bad_pad_r = mutate(clean_r, 511, b'\x04')
        bad_gap_r = mutate(clean_r, 86, b'\x01')
        bad_pad_m = mutate(key(MESH, 4, cfmt0=80), 511, b'\x02')

        capture = self.upload(
            f'R\t{clean_r}',
            f'R\t{dirty_blend_r}',
            f'R\t{bad_pad_r}',
            f'R\t{bad_gap_r}',
            f'M\t{TASK}\t{bad_pad_m}',
        )
        applied = self.run_import('--apply').stdout
        self.assertIn('1 added, 1 duplicate, 3 invalid pipeline', applied)
        text = self.read_manifest()
        self.assertIn(f'R\t{clean_r}\n', text)
        self.assertNotIn(dirty_blend_r, text)
        self.assertNotIn(bad_pad_r, text)
        self.assertNotIn(bad_gap_r, text)
        self.assertNotIn(bad_pad_m, text)
        self.assertTrue(capture.is_file())

    def test_rejected_push_keeps_capture(self):
        bare = self.init_origin()
        hook = bare / 'hooks/pre-receive'
        hook.write_text('#!/bin/sh\nexit 1\n')
        hook.chmod(0o755)
        seed = f'C\t{COMPUTE}'
        capture = self.upload(seed)

        result = self.run_import('--push', check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('pre-receive hook declined', result.stderr)
        self.assertIn(seed, self.read_manifest())
        self.assertTrue(capture.is_file())

    def test_imports_and_pushes_manifest_only_folder_for_game_without_profile(self):
        bare = self.init_origin()
        sw1_title = '0100000000000002'
        sw2_title = '0400000000000002'
        seed = f'C\t{COMPUTE}'
        mesh = f'M\t{TASK}\t{key(MESH, 4)}'

        sw1_capture = self.upload(seed, title=sw1_title)
        sw1_bad_mesh = self.upload(mesh, title=sw1_title)
        bad_update = self.upload(seed, title='0100000000000800')
        bad_dlc = self.upload(seed, title='0100000000001000')
        bad_prefix = self.upload(seed, title='0200000000000000')

        preview = self.run_import().stdout
        self.assertIn('no shader map available, client-filtered format check only', preview)
        self.assertIn('1 stage mismatch', preview)
        self.assertIn('invalid application title ID', preview)
        self.assertFalse((self.repo / 'dm/games' / sw1_title).exists())

        pushed = self.run_import('--push').stdout
        self.assertIn(f'{sw1_title}: 1 new rows (1 C)', pushed)
        self.assertIn('Deleted 1 inbox capture(s).', pushed)
        self.assertFalse(sw1_capture.exists())
        self.assertTrue(sw1_bad_mesh.is_file())
        self.assertTrue(bad_update.is_file())
        self.assertTrue(bad_dlc.is_file())
        self.assertTrue(bad_prefix.is_file())

        sw1_dir = self.repo / 'dm/games' / sw1_title
        sw1_manifest = sw1_dir / 'pso_manifest.tsv.gz'
        self.assertEqual([p.name for p in sw1_dir.iterdir()], ['pso_manifest.tsv.gz'])
        self.assertIn(seed + '\n', self.read_manifest(sw1_manifest))
        self.assertEqual(self.git('log', '-1', '--format=%s'), f'game/{sw1_title}: add prewarm seeds')
        self.assertEqual(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD').splitlines(),
                         [sw1_manifest.relative_to(self.repo).as_posix()])
        self.assertEqual(self.git('rev-parse', 'refs/heads/main', cwd=bare), self.git('rev-parse', 'HEAD'))

        # Switch 2 title without a profile accepts M rows and appends on subsequent runs.
        sw2_capture = self.upload(mesh, title=sw2_title)
        sw1_second = self.upload(f'R\t{key(VERTEX)}', title=sw1_title, version='1.0.1')
        self.run_import('--push')
        self.assertFalse(sw2_capture.exists())
        self.assertFalse(sw1_second.exists())
        sw2_manifest = self.repo / 'dm/games' / sw2_title / 'pso_manifest.tsv.gz'
        self.assertEqual([p.name for p in sw2_manifest.parent.iterdir()], ['pso_manifest.tsv.gz'])
        self.assertIn(mesh + '\n', self.read_manifest(sw2_manifest))
        self.assertIn(f'R\t{key(VERTEX)}\n', self.read_manifest(sw1_manifest))
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'tools/prewarm: import inbox seed lists')

    def test_manifest_only_folder_uses_local_shader_map_and_prunes(self):
        unprofiled = '0100000000000003'
        games_dir = self.root / 'builds'
        local = games_dir / f'Unprofiled [{unprofiled}]' / f'{unprofiled}_build' / 'profile' / unprofiled
        local.mkdir(parents=True)
        (local / 'game.tsv').write_text(
            f'title_id\t{unprofiled}\nbuild\tv0\t1.0.0\npackage\tv0\nshader_versions\tv0\n')
        (local / 'shader_map.tsv').write_text(f'cs.bin\t0\tcompute\t{COMPUTE[:-2]}\n')

        good = f'C\t{COMPUTE}'
        foreign = f'C\t{"f" * 16}_b'
        capture = self.upload(good, foreign, title=unprofiled)

        # With --games-dir, the local provisional shader map validates the capture.
        applied = self.run_import('--games-dir', str(games_dir), '--apply').stdout
        self.assertIn('1 added, 1 missing shader', applied)
        self.assertTrue(capture.is_file())
        manifest = self.repo / 'dm/games' / unprofiled / 'pso_manifest.tsv.gz'
        self.assertEqual([p.name for p in manifest.parent.iterdir()], ['pso_manifest.tsv.gz'])
        self.assertIn(good + '\n', self.read_manifest(manifest))
        self.assertNotIn(foreign, self.read_manifest(manifest))

        # Without --games-dir, the foreign row is imported; --prune with --games-dir later removes it.
        self.run_import('--apply')
        self.assertFalse(capture.exists())
        self.assertIn(foreign + '\n', self.read_manifest(manifest))

        pruned = subprocess.run(
            [sys.executable, self.repo / SCRIPT, '--prune', '--games', unprofiled, '--games-dir', str(games_dir), '--apply'],
            env=self.env, text=True, capture_output=True, check=True,
        ).stdout
        self.assertIn(f'{unprofiled}: kept 1, removed 1 (1 missing shader)', pruned)
        self.assertIn('Updated 1 manifest(s).', pruned)
        text = self.read_manifest(manifest)
        self.assertIn(good + '\n', text)
        self.assertNotIn(foreign, text)

    def test_native_row_validator_rejects_malformed_rows_with_line_numbers(self):
        cases = [
            ('crlf', f'# prewarm-filtered-v2\nC\t{COMPUTE}\r\n'.encode(), 'line 2: invalid inbox row'),
            ('blank', f'# prewarm-filtered-v2\nC\t{COMPUTE}\n\n'.encode(), 'line 3: invalid inbox row'),
            ('nul', b'# prewarm-filtered-v2\nR\t00\x0011\n', 'line 2: invalid inbox row'),
            ('nonascii', b'# prewarm-filtered-v2\nR\t00\xff\n', 'line 2: invalid inbox row'),
            ('upper', b'# prewarm-filtered-v2\nR\t00AA\n', 'line 2: invalid inbox row'),
            ('bad_s', f'# prewarm-filtered-v2\nS\t{VERTEX}\t8\n'.encode(), 'line 2: invalid inbox row'),
            ('bad_m', f'# prewarm-filtered-v2\nM\t{TASK}\t\n'.encode(), 'line 2: invalid inbox row'),
        ]
        paths = []
        for idx, (_, raw, expected) in enumerate(cases):
            digest = hashlib.sha256(raw).hexdigest()
            p = self.inbox / f'{TITLE}--1.0.{idx}--{digest}.tsv'
            p.write_bytes(raw)
            paths.append((p, expected))
        preview = self.run_import().stdout
        for p, expected in paths:
            self.assertIn(f'{p.name}: skipped file ({expected})', preview)
        self.assertIn('No manifest updates.', preview)

    def test_lazy_existing_manifest_parsing_handles_invalid_and_normalized_duplicates(self):
        def mutate(hex_key, offset, data):
            raw = bytearray.fromhex(hex_key)
            raw[offset:offset + len(data)] = data
            return raw.hex()

        clean_r = mutate(mutate(key(SECOND_VERTEX, cfmt0=80), 148, (1).to_bytes(4, 'little')),
                         160, (0x0000000486021828).to_bytes(8, 'little'))
        dirty_r = mutate(clean_r, 160, (0x48d2800486021828).to_bytes(8, 'little'))
        seed = f'# Original header\nR\t00\nR\t{clean_r}\nnot a valid row\n'
        self.manifest.write_bytes(gzip.compress(seed.encode('utf-8'), compresslevel=6, mtime=0))

        # First capture has an invalid pipeline that also appears in the manifest, plus an exact valid duplicate.
        c1 = self.upload('R\t00', f'R\t{clean_r}')
        # Second capture has a non-canonical duplicate of clean_r, forcing lazy manifest parsing.
        c2 = self.upload(f'R\t{dirty_r}')
        # Third capture repeats dirty_r to exercise seen_raw caching after semantic dedup.
        c3 = self.upload(f'R\t{dirty_r}', version='1.0.2')

        applied = self.run_import('--apply').stdout
        self.assertIn(f'{c1.name}: 1 duplicate, 1 invalid pipeline', applied)
        self.assertIn(f'{c2.name}: 1 duplicate', applied)
        self.assertIn(f'{c3.name}: 1 duplicate', applied)
        self.assertIn('No manifest updates.', applied)
        self.assertTrue(c1.is_file())
        self.assertFalse(c2.exists())
        self.assertFalse(c3.exists())

    def test_version_specific_geo_pairs_do_not_leak_across_versions_in_same_run(self):
        local = self.add_local_profile()
        shutil.copyfile(self.manifest.with_name('shader_map.tsv'), local / 'shader_map.tsv')
        update_pair = f'{SECOND_VERTEX[:-2]}\t{GEOMETRY[:-2]}'
        (local / 'geo_pairs.tsv').write_text(update_pair + '\n')

        # Ensure v1.0.1 sorts before v1.0.0 via explicit mtime so v1.0.1 hits geo_pairs.tsv first.
        c_update = self.upload(f'G\t{update_pair}', version='1.0.1')
        c_base = self.upload(f'G\t{update_pair}', version='1.0.0')
        os.utime(c_update, (1_000_000, 1_000_000))
        os.utime(c_base, (2_000_000, 2_000_000))

        applied = self.run_import('--apply').stdout
        self.assertIn(f'{c_update.name}: 1 duplicate', applied)
        self.assertIn(f'{c_base.name}: 1 added', applied)
        self.assertIn(f'G\t{update_pair}\n', self.read_manifest())
        self.assertFalse(c_update.exists())
        self.assertFalse(c_base.exists())

    def test_append_preserves_existing_gzip_prefix_and_falls_back_when_rewriting(self):
        before = self.manifest.read_bytes()
        c1 = self.upload(f'C\t{COMPUTE}')
        self.run_import('--apply')
        self.assertFalse(c1.exists())
        after1 = self.manifest.read_bytes()
        self.assertTrue(after1.startswith(before))
        self.assertGreater(len(after1), len(before))
        self.assertEqual(self.read_manifest(), self.original + f'# Inbox captures from 1.0.0.\nC\t{COMPUTE}\n')

        c2 = self.upload(f'R\t{key(SECOND_VERTEX)}', version='1.0.2')
        self.run_import('--apply')
        self.assertFalse(c2.exists())
        after2 = self.manifest.read_bytes()
        self.assertTrue(after2.startswith(after1))
        self.assertEqual(
            self.read_manifest(),
            self.original + f'# Inbox captures from 1.0.0.\nC\t{COMPUTE}\n'
            + f'# Inbox captures from 1.0.2.\nR\t{key(SECOND_VERTEX)}\n',
        )

        # Missing trailing newline must rewrite so the new header starts on its own line.
        no_nl = f'# Original header\nR\t{key(VERTEX)}'
        no_nl_gz = gzip.compress(no_nl.encode('utf-8'), compresslevel=6, mtime=0)
        self.manifest.write_bytes(no_nl_gz)
        self.upload(f'C\t{COMPUTE}')
        self.run_import('--apply')
        self.assertFalse(self.manifest.read_bytes().startswith(no_nl_gz))
        self.assertEqual(self.read_manifest(), no_nl + f'\n# Inbox captures from 1.0.0.\nC\t{COMPUTE}\n')

        # Provisional placeholder line must still be stripped via rewrite.
        provisional = f'# Provisional profile: empty until recorded on the Mac\nR\t{key(VERTEX)}\n'
        prov_gz = gzip.compress(provisional.encode('utf-8'), compresslevel=6, mtime=0)
        self.manifest.write_bytes(prov_gz)
        self.upload(f'C\t{COMPUTE}')
        self.run_import('--apply')
        self.assertFalse(self.manifest.read_bytes().startswith(prov_gz))
        self.assertEqual(self.read_manifest(), f'R\t{key(VERTEX)}\n# Inbox captures from 1.0.0.\nC\t{COMPUTE}\n')

    def test_push_deltas_multiple_large_manifests_with_path_walk(self):
        titles = [f'010000000000001{i}' for i in range(5)]
        originals = {}
        for idx, title in enumerate(titles):
            profile = self.manifest.parent.with_name(title)
            profile.mkdir()
            (profile / 'game.tsv').write_text(f'title_id\t{title}\nname\tGame {idx}\nbuild\tv0\t1.0.0\npackage\tv0\n')
            # High-entropy valid C rows (~100 KiB compressed per manifest -> ~500 KiB across 5 profiles).
            rows = ['# Large seed\n']
            for n in range(10_000):
                h = hashlib.blake2b(f'{idx}:{n}'.encode(), digest_size=8).hexdigest()
                rows.append(f'C\t{h}_b\n')
            gz = gzip.compress(''.join(rows).encode('utf-8'), compresslevel=6, mtime=0)
            (profile / 'pso_manifest.tsv.gz').write_bytes(gz)
            originals[title] = gz
        total_bytes = sum(len(gz) for gz in originals.values())
        self.assertGreater(total_bytes, 300_000)

        bare = self.init_origin()
        self.git('repack', '-adb')
        self.git('repack', '-adb', cwd=bare)

        wire = self.root / 'push-wire.bin'
        wrapper = self.root / 'receive-pack-wrap.sh'
        wrapper.write_text(f'#!/bin/sh\ntee "{wire}" | exec git-receive-pack "$@"\n')
        wrapper.chmod(0o755)
        self.git('config', 'remote.origin.receivepack', str(wrapper))

        captures = [self.upload(f'C\t{COMPUTE}', title=title) for title in titles]
        self.run_import('--push')
        for capture in captures:
            self.assertFalse(capture.exists())
        for title, old_gz in originals.items():
            manifest = self.manifest.parent.with_name(title) / 'pso_manifest.tsv.gz'
            new_gz = manifest.read_bytes()
            self.assertTrue(new_gz.startswith(old_gz))
            self.assertTrue(self.read_manifest(manifest).endswith(f'# Inbox captures from 1.0.0.\nC\t{COMPUTE}\n'))
        self.assertEqual(self.git('rev-parse', 'refs/heads/main', cwd=bare), self.git('rev-parse', 'HEAD'))

        help_out = subprocess.run(['git', 'pack-objects', '-h'], cwd=self.root, env=self.env,
                                  text=True, capture_output=True).stderr
        if '--path-walk' in help_out:
            self.assertLess(wire.stat().st_size, total_bytes // 10)

    def test_legacy_sparse_flag_deduplicates_rewrites_on_import_and_prune(self):
        # sparse=1 duplicates an existing sparse=0 row; an unpaired sparse=1 row is rewritten to 00;
        # sparse=2 is preserved as distinct; sparse=3 is rejected as invalid.
        dup_r = f'R\t{key(VERTEX, sparse=1)}'
        new_r_legacy = f'R\t{key(SECOND_VERTEX, sparse=1)}'
        new_r_norm = f'R\t{key(SECOND_VERTEX, sparse=0)}'
        new_r_sparse2 = f'R\t{key(SECOND_VERTEX, sparse=2)}'
        bad_r_sparse3 = f'R\t{key(SECOND_VERTEX, sparse=3)}'
        new_m_legacy = f'M\t{TASK}\t{key(MESH, 4, sparse=1)}'
        new_m_norm = f'M\t{TASK}\t{key(MESH, 4, sparse=0)}'
        new_m_sparse2 = f'M\t{TASK}\t{key(MESH, 4, sparse=2)}'

        self.upload(dup_r, new_r_legacy, new_r_norm, new_r_sparse2, bad_r_sparse3, new_m_legacy, new_m_sparse2)
        applied = self.run_import('--apply').stdout
        self.assertIn('4 added, 2 duplicate, 1 invalid pipeline', applied)
        text = self.read_manifest()
        self.assertIn(new_r_norm, text)
        self.assertNotIn(new_r_legacy, text)
        self.assertIn(new_r_sparse2, text)
        self.assertNotIn(bad_r_sparse3, text)
        self.assertIn(new_m_norm, text)
        self.assertNotIn(new_m_legacy, text)
        self.assertIn(new_m_sparse2, text)

        # --prune must also rewrite an unpaired sparse=1 row in place even when 0 rows are removed.
        unpaired_seed = f'# Original header\n{new_r_legacy}\n{new_m_sparse2}\n'
        self.manifest.write_bytes(gzip.compress(unpaired_seed.encode('utf-8'), compresslevel=6, mtime=0))
        pruned = subprocess.run(
            [sys.executable, self.repo / SCRIPT, '--prune', '--apply'],
            env=self.env, text=True, capture_output=True, check=True,
        ).stdout
        self.assertIn('kept 2, removed 0, normalized 1', pruned)
        self.assertEqual(self.read_manifest(), f'# Original header\n{new_r_norm}\n{new_m_sparse2}\n')

    def test_macnative_import_truncates_names_and_skips_a2c(self):
        def mac_key(hex_key, shader=VERTEX, a2c=0):
            raw = bytes.fromhex(hex_key)
            header = raw[48:86]
            state = bytearray(raw[88:88 + 344])
            state[68:72] = a2c.to_bytes(4, 'little')
            vertex = f'{shader[:-2]}-{"a" * 12}_b'.encode().ljust(80, b'\0')
            return (vertex + bytes(80) + header + b'\0\0' + bytes(state)).hex()

        source = self.root / 'MacNativeGames' / 'games' / 'example' / 'assets'
        source.mkdir(parents=True)
        (source.parent / 'README.md').write_text(f'# Example (title `{TITLE}`)\n')
        new, dup, bad = mac_key(key(SECOND_VERTEX), SECOND_VERTEX), mac_key(key(VERTEX)), mac_key(key(SECOND_VERTEX), SECOND_VERTEX, a2c=2)
        (source / 'shader_list.tsv').write_text(f'# list\nR\t{new}\nR\t{dup}\nR\t{bad}\nR\t{new}\n')
        preview = subprocess.run([sys.executable, self.repo / SCRIPT, '--macnative', str(self.root / 'MacNativeGames'),
                                  '--games', TITLE], env=self.env, text=True, capture_output=True, check=True).stdout
        self.assertIn('2 converted, 1 duplicate, 1 skipped', preview)
        self.assertIn('Preview:', preview)
        self.assertEqual(self.read_manifest(), self.original)
        applied = subprocess.run([sys.executable, self.repo / SCRIPT, '--macnative', str(self.root / 'MacNativeGames'),
                                  '--games', TITLE, '--apply'], env=self.env, text=True, capture_output=True, check=True).stdout
        self.assertIn('1 added, 1 duplicate', applied)
        raw = bytes.fromhex(key(SECOND_VERTEX))
        expected = (SECOND_VERTEX.encode().ljust(24, b'\0') + bytes(24) + raw[48:86] + b'\0\0' + raw[88:88 + 344]).hex()
        self.assertEqual(self.read_manifest(), self.original + '# Inbox captures from 1.0.0.\n' + f'R\t{expected}\n')

    def test_storage_check_count_deduplicates_and_is_rewritten(self):
        # sb_checked=1 says that a storage binding did not fit, not which: the row is the one with 0. Hosts before that reading get 0, too.
        norm_r, norm_m = f'R\t{key(SECOND_VERTEX)}', f'M\t{TASK}\t{key(MESH, 4)}'
        old_r, old_m = f'R\t{key(SECOND_VERTEX, sb_checked=1)}', f'M\t{TASK}\t{key(MESH, 4, sb_checked=1)}'
        both = f'R\t{key(SECOND_VERTEX, sparse=1, sb_checked=1)}'
        self.upload(f'R\t{key(VERTEX, sb_checked=1)}', old_r, norm_r, both, old_m, f'R\t{key(SECOND_VERTEX, sb_checked=2)}')
        self.assertIn('2 added, 3 duplicate, 1 invalid pipeline', self.run_import('--apply').stdout)
        text = self.read_manifest()
        self.assertIn(norm_r, text)
        self.assertIn(norm_m, text)
        self.assertNotIn(old_r, text)
        self.assertNotIn(old_m, text)

        self.manifest.write_bytes(gzip.compress(f'{both}\n{old_m}\n'.encode(), compresslevel=6, mtime=0))
        pruned = subprocess.run(
            [sys.executable, self.repo / SCRIPT, '--prune', '--apply'],
            env=self.env, text=True, capture_output=True, check=True,
        ).stdout
        self.assertIn('kept 2, removed 0, normalized 2', pruned)
        self.assertEqual(self.read_manifest(), f'{norm_r}\n{norm_m}\n')
