"""NSP script --romfs bundle|separate (scripts/build_ipa_from_nsp.py): the option and setting, and the push_romfs.sh command printed for a separate build. No game files or Xcode needed."""
import hashlib
import importlib.util
from io import BytesIO
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from xml.etree import ElementTree as ET
from zipfile import ZipFile

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', REPO / 'scripts/build_ipa_from_nsp.py')
assert spec is not None and spec.loader is not None
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
spec = importlib.util.spec_from_file_location('romfs_image', REPO / 'dm/tools/romfs_image.py')
assert spec is not None and spec.loader is not None
romfs_image = importlib.util.module_from_spec(spec); spec.loader.exec_module(romfs_image)


def make_image(root, name, data):
    source = root / 'source'
    config = source / name
    config.parent.mkdir(parents=True)
    config.write_bytes(data)
    (source / 'other.bin').write_bytes(b'other')
    image = root / 'RomFS.img'
    romfs_image.pack(source, image)
    return image


class RomfsOption(unittest.TestCase):
    def test_option_and_setting(self):
        self.assertEqual(nsp.ROMFS, 'bundle')   # the default build is the one that always was
        self.assertIsNone(nsp.parse_args([]).romfs)
        self.assertEqual(nsp.parse_args(['--romfs', 'separate']).romfs, 'separate')
        with self.assertRaises(SystemExit), mock.patch('sys.stderr'): nsp.parse_args(['--romfs', 'maybe'])

    def test_separate_cannot_be_a_mac_build(self):
        with tempfile.TemporaryDirectory() as t, mock.patch.object(nsp, 'apple_silicon', return_value=True):
            with self.assertRaises(nsp.BuildError) as e: nsp.main(nsp.parse_args(['--platform', 'mac', '--romfs', 'separate', '-k', t, t]))
            self.assertIn('--romfs separate', str(e.exception))

    def test_separate_requires_keeping_the_image_for_deployment(self):
        for options, settings in ((['--romfs', 'separate', '--no-keep-extracted'], {'ROMFS': 'bundle', 'KEEP_EXTRACTED': True}),
                                  ([], {'ROMFS': 'separate', 'KEEP_EXTRACTED': False})):
            with self.subTest(options=options, settings=settings), tempfile.TemporaryDirectory() as t, mock.patch.multiple(nsp, **settings):
                with self.assertRaises(nsp.BuildError) as e:
                    nsp.main(nsp.parse_args([*options, '-k', t, t]))
                self.assertIn('--romfs separate requires --keep-extracted', str(e.exception))

    def test_push_command_names_the_image(self):
        said = []
        with tempfile.TemporaryDirectory() as t, mock.patch.object(nsp.PROG, 'say', side_effect=said.append):
            src = Path(t) / 'src'; (src / 'Data').mkdir(parents=True); (src / 'Data' / 'a').write_bytes(b'x')
            romfs_image.pack(src, Path(t) / 'RomFS.img')
            image = nsp.rfs.source(t)   # as main passes it: a romfs.Path, which sees the image's root as a folder (GitHub issue #530)
            nsp.say_push_romfs(image, 'org.nxnative.01007ef00011e000')
            text = '\n'.join(said)
            self.assertIn(f'scripts/push_romfs.sh <device UDID> org.nxnative.01007ef00011e000 "{image}"', text)
            self.assertIn('needed again only when the image changed', text)
            self.assertNotIn('[RED]', text)
            said.clear(); nsp.say_push_romfs(nsp.rfs.Path(src), 'org.x'); self.assertIn('[RED]', '\n'.join(said))   # a folder has no identity


class NativeDefaults(unittest.TestCase):
    title = 0x010037C022390000
    spec_path = 'resources/specifications.xml'
    spec = br"""<gameinfo>
      <spec><conditions><!-- Default for all hardware --></conditions><uuid>OriginalDefaultUUID</uuid>
        <regkey path="Software\IO Interactive\Hitman Absolution\Setup">
          <value name="IdleFPS" type="integer">30</value>
          <value name="ResponsiveFPS" type="integer">30</value>
          <value name="FPSTarget" type="integer">30</value>
        </regkey>
      </spec>
      <spec><conditions><OS_version_major><equal>2</equal></OS_version_major></conditions>
        <regkey path="Software\IO Interactive\Hitman Absolution\Setup">
          <value name="IdleFPS" type="integer">30</value>
        </regkey>
      </spec></gameinfo>"""

    def test_pack_trinity_script_with_new_directories_and_reuse(self):
        title = 0x0100A3D008C5C000
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            src = root / 'source'
            for name, data in (('arc/data.trpfd', b'original'), ('arc/data.trpfs', b'archive'),
                               ('z/keep.txt', b'kept')):
                p = src / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            romfs_image.pack(src, root / 'RomFS.img')
            original = nsp.rfs.source(root)

            def make_overlay(source, overlay):
                self.assertEqual(source, original)
                for name, data in ((nsp.TRINITY_DESCRIPTOR, b'updated'), (nsp.TRINITY_SCRIPT, b'script')):
                    p = overlay / name
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(data)

            self.assertEqual(nsp.packed_romfs(REPO, root, title), original)
            producer = mock.Mock(side_effect=make_overlay)
            packed = nsp.packed_romfs(REPO, root, title, trinity_overlay=producer)
            self.assertEqual((packed / nsp.TRINITY_SCRIPT).read_bytes(), b'script')
            self.assertEqual((packed / nsp.TRINITY_DESCRIPTOR).read_bytes(), b'updated')
            self.assertEqual((original / nsp.TRINITY_DESCRIPTOR).read_bytes(), b'original')
            self.assertFalse((original / 'script').exists())
            self.assertEqual((packed / 'z/keep.txt').read_bytes(), b'kept')
            self.assertEqual(nsp.packed_romfs(REPO, root, title, trinity_overlay=producer), packed)
            producer.assert_called_once()

    def test_trinity_overlay_cache_invalidates_when_split_modules_change(self):
        title = 0x0100A3D008C5C000
        tracked = nsp.python_tool_files(REPO, 'dm/gfx/tools/trinity_steps.py', ('dm/gfx/tools', 'dm/tools'))
        rels = {p.relative_to(REPO).as_posix() for p in tracked}
        self.assertTrue({'dm/gfx/tools/trinity_steps.py', 'dm/gfx/tools/split/formats.py',
                         'dm/gfx/tools/split/compression.py', 'dm/tools/romfs.py'} <= rels)
        self.assertNotIn('dm/gfx/tools/shader_split.py', rels)
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            fake_repo = root / 'repo'
            for path in [*tracked, REPO / 'dm/gfx/tools/shader_split.py']:
                dst = fake_repo / path.relative_to(REPO)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dst)
            src = root / 'source'
            for name, data in (('arc/data.trpfd', b'original'), ('arc/data.trpfs', b'archive')):
                p = src / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
            romfs_image.pack(src, root / 'RomFS.img')

            gen = [0]
            def make_overlay(_source, overlay):
                gen[0] += 1
                tag = f'v{gen[0]}'.encode()
                for name, data in ((nsp.TRINITY_DESCRIPTOR, b'desc-' + tag), (nsp.TRINITY_SCRIPT, b'script-' + tag)):
                    p = overlay / name
                    p.parent.mkdir(parents=True, exist_ok=True)
                    p.write_bytes(data)

            packed = nsp.packed_romfs(fake_repo, root, title, trinity_overlay=make_overlay)
            self.assertEqual((gen[0], (packed / nsp.TRINITY_SCRIPT).read_bytes()), (1, b'script-v1'))
            self.assertEqual(nsp.packed_romfs(fake_repo, root, title, trinity_overlay=make_overlay), packed)
            self.assertEqual(gen[0], 1)

            # Unrelated shader_split.py compatibility shim does not invalidate trinity_steps's overlay.
            shim = fake_repo / 'dm/gfx/tools/shader_split.py'
            shim.write_bytes(shim.read_bytes() + b'\n# shim change\n')
            self.assertEqual(nsp.packed_romfs(fake_repo, root, title, trinity_overlay=make_overlay), packed)
            self.assertEqual(gen[0], 1)

            # Editing either extracted decoder module or romfs.py invalidates and regenerates the overlay.
            for expected, rel in enumerate(('dm/gfx/tools/split/formats.py',
                                            'dm/gfx/tools/split/compression.py',
                                            'dm/tools/romfs.py'), 2):
                with self.subTest(rel=rel):
                    mod = fake_repo / rel
                    mod.write_bytes(mod.read_bytes() + b'\n# decoder change\n')
                    packed = nsp.packed_romfs(fake_repo, root, title, trinity_overlay=make_overlay)
                    self.assertEqual(gen[0], expected)
                    self.assertEqual((packed / nsp.TRINITY_SCRIPT).read_bytes(), f'script-v{expected}'.encode())

    def test_python_tool_files_follows_packages_and_relative_imports(self):
        with tempfile.TemporaryDirectory() as t:
            repo = Path(t)
            files = {
                'tools/entry.py': 'from pkg.sub import a\nfrom pkg import b\n',
                'tools/pkg/__init__.py': '',
                'tools/pkg/sub.py': 'a = 1\n',
                'tools/pkg/b.py': 'from . import c\nfrom .nested import d\n',
                'tools/pkg/c.py': 'c = 1\n',
                'tools/pkg/nested/__init__.py': '',
                'tools/pkg/nested/d.py': 'from .. import e\n',
                'tools/pkg/e.py': 'e = 1\n',
                'tools/pkg/unused.py': 'unused = 1\n',
            }
            for rel, body in files.items():
                p = repo / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body)
            found = {p.relative_to(repo).as_posix() for p in nsp.python_tool_files(repo, 'tools/entry.py', ('tools',))}
            self.assertEqual(found, set(files) - {'tools/pkg/unused.py'})

    def test_trinity_steps_cli_runs_without_dm_game(self):
        env = {k: v for k, v in os.environ.items() if k != 'DM_GAME'}
        res = subprocess.run([sys.executable, REPO / 'dm/gfx/tools/trinity_steps.py', '--help'],
                             env=env, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_pack_redengine_command_line_from_the_root(self):
        for shader_cache, native in ((True, None), (True, b'-native'), (False, None)):
            with self.subTest(shader_cache=shader_cache, native=native), tempfile.TemporaryDirectory() as t:
                root = Path(t)
                src = root / 'source'
                (src / 'bin').mkdir(parents=True)
                (src / 'bin/gameconf.cfg').write_bytes(b'game config')
                (src / 'commandline.txt').write_bytes(b'-from-root')
                if native is not None:
                    (src / 'bin/commandline.txt').write_bytes(native)
                if shader_cache:
                    (src / 'content/content0').mkdir(parents=True)
                    (src / 'content/content0/shaderswitch2.cache').touch()
                romfs_image.pack(src, root / 'RomFS.img')
                original = nsp.rfs.source(root)
                packed = nsp.packed_romfs(REPO, root, self.title + 1)
                if shader_cache and native is None:
                    self.assertEqual((packed / 'bin/commandline.txt').read_bytes(), b'-from-root')
                    self.assertFalse((original / 'bin/commandline.txt').exists())
                    with mock.patch.object(nsp.pack_dump, 'clone', side_effect=AssertionError('already staged')):
                        self.assertEqual(nsp.packed_romfs(REPO, root, self.title + 1), packed)
                else:
                    self.assertEqual(packed, original)

    def test_pack_an_optional_boot_file_only_when_missing(self):
        title = 0x01005CA01580E000
        path = 'app_config/boot_config.xml'
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            make_image(root, 'app_config/region_useu.txt', b'USEU')
            source = nsp.rfs.source(root)
            packed = nsp.packed_romfs(REPO, root, title)
            self.assertNotEqual(packed, source)
            self.assertEqual((packed / 'app_config/region_useu.txt').read_bytes(), b'USEU')
            self.assertEqual((packed / 'other.bin').read_bytes(), b'other')
            self.assertFalse((source / path).exists())
            config = ET.fromstring((packed / path).read_bytes())
            self.assertEqual(config.findtext("./params/param[@name='fps']"), '60')
            with mock.patch.object(nsp.pack_dump, 'clone', side_effect=AssertionError('already staged')):
                self.assertEqual(nsp.packed_romfs(REPO, root, title), packed)

            existing = root / 'another-build'
            make_image(existing, path, b'<Application/>')
            source = nsp.rfs.source(existing)
            self.assertEqual(nsp.packed_romfs(REPO, existing, title), source)
            self.assertEqual((source / path).read_bytes(), b'<Application/>')

    def test_optional_defaults_follow_matched_profile_dir(self):
        title = 0x01004B10157F2000
        path = 'app_config/boot_config.xml'
        profile = nsp.gamemod.load('01005CA01580E000')
        bid = profile.builds()['v65536']['main']
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            make_image(root, 'app_config/region_asia.txt', b'ASIA')
            main = root / 'ExeFS/main'
            main.parent.mkdir()
            main.write_bytes(b'NSO0' + bytes(0x3c) + bytes.fromhex(bid))
            alias = nsp.same_build(root, title, {'extracted': True, 'updates': [(65536, root)]}, None, REPO, {})
            self.assertEqual(alias[0].id, profile.id)
            source = nsp.rfs.source(root)
            self.assertEqual(nsp.packed_romfs(REPO, root, title), source)
            packed = nsp.packed_romfs(REPO, root, title, profile_dir=alias[0].dir)
            self.assertEqual((packed / path).read_bytes(), profile.table('romfs_defaults/' + path).read_bytes())
            self.assertEqual((packed / 'app_config/region_asia.txt').read_bytes(), b'ASIA')
            self.assertFalse((source / path).exists())

            # Different update of the same aliased title (e.g., --package v0) still inherits game-bound defaults.
            other_build = root / 'other-build'
            make_image(other_build, 'app_config/region_asia.txt', b'ASIA')
            (other_build / 'ExeFS').mkdir()
            (other_build / 'ExeFS/main').write_bytes(b'NSO0' + bytes(0x4c))
            packed_other = nsp.packed_romfs(REPO, other_build, title, profile_dir=alias[0].dir)
            self.assertEqual((packed_other / path).read_bytes(), profile.table('romfs_defaults/' + path).read_bytes())

            own = root / 'dm/games' / f'{title:016X}' / 'romfs_defaults' / path
            own.parent.mkdir(parents=True)
            own.write_bytes(b'<Application/>')
            self.assertEqual((nsp.packed_romfs(root, root, title, profile_dir=alias[0].dir) / path).read_bytes(), own.read_bytes())

            existing = root / 'custom'
            make_image(existing, path, b'<Application custom="1"/>')
            self.assertEqual(nsp.packed_romfs(REPO, existing, title, profile_dir=alias[0].dir), nsp.rfs.source(existing))

    def test_table_defaults_follow_matched_profile_dir(self):
        title = 0x0100E0A01DD2FFFF
        profile = nsp.gamemod.load('0100E0A01DD20000')
        path = 'Config/BGE.ini'
        config = b'RefreshRate_Switch = 30\r\nPresentationInterval_Switch = 2\r\n'
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            make_image(root, path, config)
            source = nsp.rfs.source(root)
            self.assertEqual(nsp.packed_romfs(REPO, root, title), source)
            packed = nsp.packed_romfs(REPO, root, title, profile_dir=profile.dir)
            self.assertEqual((packed / path).read_bytes(), b'RefreshRate_Switch = 60\r\nPresentationInterval_Switch = 1\r\n')
            self.assertEqual((source / path).read_bytes(), config)

            # An edition's own *_defaults.tsv takes precedence over the matched profile's table, regardless of adapter order.
            own_dir = root / 'dm/games' / f'{title:016X}'
            own_dir.mkdir(parents=True)
            (own_dir / 'ini_defaults.tsv').write_text(f'{path}\nRefreshRate_Switch\t30\t120\n')
            other_profile = root / 'other_profile'
            other_profile.mkdir()
            (other_profile / 'feral_defaults.tsv').write_text('Software\\X\tFPS\t60\n')
            packed_own = nsp.packed_romfs(root, root, title, profile_dir=other_profile)
            self.assertEqual((packed_own / path).read_bytes(), b'RefreshRate_Switch = 120\r\nPresentationInterval_Switch = 2\r\n')

            # Unrecognized values still fail closed to the stock image.
            mismatch = root / 'mismatch'
            make_image(mismatch, path, b'RefreshRate_Switch = 45\r\nPresentationInterval_Switch = 2\r\n')
            with mock.patch.object(nsp, 'say') as say:
                self.assertEqual(nsp.packed_romfs(REPO, mismatch, title, profile_dir=profile.dir), nsp.rfs.source(mismatch))
            self.assertIn('Using the original game image', say.call_args.args[0])

    def test_pack_game_defaults_without_touching_original(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            stock = make_image(root, self.spec_path, self.spec)
            self.assertEqual(nsp.packed_romfs(REPO, root, self.title + 1), nsp.rfs.source(root))
            packed = nsp.packed_romfs(REPO, root, self.title)
            self.assertNotEqual(packed, nsp.rfs.source(root))
            self.assertEqual((nsp.rfs.source(root) / self.spec_path).read_bytes(), self.spec)
            self.assertEqual((packed / 'other.bin').read_bytes(), b'other')
            self.assertFalse(romfs_image.same_identity(romfs_image.identity(stock), romfs_image.identity(packed)))
            specs = ET.fromstring((packed / self.spec_path).read_bytes()).findall('spec')
            self.assertEqual([(v.get('name'), v.text) for v in specs[0].findall('regkey/value')],
                             [('IdleFPS', '60'), ('ResponsiveFPS', '60'), ('FPSTarget', '30')])
            self.assertEqual(specs[0].findtext('uuid'), 'OriginalDefaultUUID')
            self.assertEqual(specs[1].findtext('regkey/value'), '30')
            with mock.patch.object(nsp.pack_dump, 'clone', side_effect=AssertionError('already staged')):
                self.assertEqual(nsp.packed_romfs(REPO, root, self.title), packed)

    def test_missing_or_ambiguous_setting_keeps_original(self):
        changed = self.spec.replace(b'name="ResponsiveFPS"', b'name="IdleFPS"')
        with tempfile.TemporaryDirectory() as t, mock.patch.object(nsp, 'say') as say:
            root = Path(t)
            make_image(root, self.spec_path, changed)
            self.assertEqual(nsp.packed_romfs(REPO, root, self.title), nsp.rfs.source(root))
            self.assertIn('Using the original game image', say.call_args.args[0])
            self.assertFalse((root / 'RomFS.defaults.img').exists())


class IniDefaults(unittest.TestCase):
    title = 0x0100E0A01DD20000
    path = 'Config/BGE.ini'
    config = (b'# RefreshRate_Switch = 30\r\n'
              b'RefreshRate_Switch = 30  # keep this comment\r\n'
              b'PresentationInterval_Switch\t= 2\r\n'
              b'RefreshRate_PC_Low=30\r\n')
    expected = (b'# RefreshRate_Switch = 30\r\n'
                b'RefreshRate_Switch = 60  # keep this comment\r\n'
                b'PresentationInterval_Switch\t= 1\r\n'
                b'RefreshRate_PC_Low=30\r\n')

    def test_stage_named_values_and_reuse_image(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            make_image(root, self.path, self.config)
            source = nsp.rfs.source(root)
            staged = nsp.packed_romfs(REPO, root, self.title)
            self.assertNotEqual(staged, source)
            self.assertEqual((staged / self.path).read_bytes(), self.expected)
            self.assertEqual((source / self.path).read_bytes(), self.config)
            self.assertEqual((staged / 'other.bin').read_bytes(), b'other')
            with mock.patch.object(nsp.pack_dump, 'clone', side_effect=AssertionError('already staged')):
                self.assertEqual(nsp.packed_romfs(REPO, root, self.title), staged)

    def test_ambiguous_or_unknown_setting_keeps_both_original_values(self):
        for config in (self.config + b'PresentationInterval_Switch=2\r\n',
                       self.config.replace(b'= 2\r\n', b'= 3\r\n')):
            with self.subTest(config=config), tempfile.TemporaryDirectory() as t:
                root = Path(t)
                make_image(root, self.path, config)
                source = nsp.rfs.source(root)
                with mock.patch.object(nsp, 'say') as say:
                    self.assertEqual(nsp.packed_romfs(REPO, root, self.title), source)
                self.assertIn('PresentationInterval_Switch', say.call_args.args[0])
                self.assertEqual((source / self.path).read_bytes(), config)
                self.assertFalse((root / 'RomFS.defaults.img').exists())


class KtDefaults(unittest.TestCase):
    title = 0x0100041018810000
    path = 'COMMON/SETTINGS/SETTINGS.CFG'
    config = b'''Engine.Device =
{
    PS4 = {
        VSyncMode = "E_VSYNCMODE_30FPS",
    },
    Switch =
    {
        Width = 1920,
        VSyncMode = "E_VSYNCMODE_30FPS", -- Switch device setting
    },
}
Engine.Renderer =
{
    Switch = {
        OptimalFrameDuration_ms = 31.0,
    },
}
'''.replace(b'\n', b'\r\n')

    def test_pack_only_switch_vsync_default(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            make_image(root, self.path, self.config)
            packed = nsp.packed_romfs(REPO, root, self.title)
            expected = self.config.replace(b'30FPS", -- Switch', b'60FPS", -- Switch')
            self.assertEqual((packed / self.path).read_bytes(), expected)
            self.assertEqual((packed / 'other.bin').read_bytes(), b'other')
            self.assertEqual((nsp.rfs.source(root) / self.path).read_bytes(), self.config)
            with mock.patch.object(nsp.pack_dump, 'clone', side_effect=AssertionError('already staged')):
                self.assertEqual(nsp.packed_romfs(REPO, root, self.title), packed)

    def test_ambiguous_or_missing_switch_vsync_keeps_original(self):
        field = b'VSyncMode = "E_VSYNCMODE_30FPS", -- Switch device setting'
        for replacement in (field + b'\r\n        ' + field, b''):
            config = self.config.replace(field, replacement)
            with self.subTest(replacement=replacement), tempfile.TemporaryDirectory() as t, mock.patch.object(nsp, 'say') as say:
                root = Path(t)
                make_image(root, self.path, config)
                self.assertEqual(nsp.packed_romfs(REPO, root, self.title), nsp.rfs.source(root))
                self.assertIn('expected one Switch VSyncMode', say.call_args.args[0])


class BasilDefaults(unittest.TestCase):
    title = 1
    path = 'basil/Scenes.bin'
    name = b'Scene.Performance'

    def archive(self, *, padding=0, duplicate=False, kind=0x00060007):
        # A unit can move when a different compiled scene grows.
        header = nsp.basil_defaults.XBIN
        unit = bytearray(40)
        unit[:8] = header
        struct.pack_into('<I', unit, 8, len(unit))
        unit[32:40] = bytes.fromhex('0b010400 1e000000')
        count = 2 if duplicate else 1
        table = 100 if kind == 0x00020007 else 36
        label = table + 8 * count
        start = (label + 4 + len(self.name) + 4) & ~3
        start += padding
        data = bytearray(start + len(unit))
        data[:8] = header
        struct.pack_into('<I', data, 8, len(data))
        struct.pack_into('<I', data, 16, kind)
        struct.pack_into('<II', data, 28, count, table)
        for i in range(count):
            struct.pack_into('<II', data, table + 8 * i, label, start)
        struct.pack_into('<I', data, label, len(self.name))
        data[label + 4:label + 4 + len(self.name)] = self.name
        data[start:] = unit
        return bytes(data), hashlib.sha256(unit).hexdigest()

    def rules(self, root, digest):
        profile = root / 'dm/games' / f'{self.title:016X}'
        profile.mkdir(parents=True)
        (profile / 'basil_defaults.tsv').write_text(
            f'{self.path}\t{self.name.decode()}\t{digest}\n'
            '0x20\t0b010400\t0b010c00\n0x24\t1e000000\t3c000000\n')

    def test_selects_the_named_unit_after_relocation(self):
        for kind, padding in ((0x00060007, 0), (0x00020007, 128)):
            with self.subTest(kind=kind, padding=padding), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                stock, digest = self.archive(padding=padding, kind=kind)
                self.rules(root, digest)
                make_image(root, self.path, stock)
                packed = nsp.packed_romfs(root, root, self.title)
                self.assertEqual((packed / self.path).read_bytes(), stock[:-8] + bytes.fromhex('0b010c00 3c000000'))
                self.assertEqual((nsp.rfs.source(root) / self.path).read_bytes(), stock)

    def test_unrecognized_or_ambiguous_unit_keeps_original(self):
        stock, digest = self.archive()
        duplicate, _ = self.archive(duplicate=True)
        for data in (stock[:-1], stock[:-12] + b'edit' + stock[-8:], stock[:-4] + b'edit', duplicate):
            with self.subTest(size=len(data)), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.rules(root, digest)
                make_image(root, self.path, data)
                with mock.patch.object(nsp, 'say') as say:
                    self.assertEqual(nsp.packed_romfs(root, root, self.title), nsp.rfs.source(root))
                self.assertIn('Using the original game image', say.call_args.args[0])
                self.assertFalse((root / 'RomFS.defaults.img').exists())

    def test_already_patched_dump_reuses_its_source_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stock, digest = self.archive()
            self.rules(root, digest)
            make_image(root, self.path, stock[:-8] + bytes.fromhex('0b010c00 3c000000'))
            with mock.patch.object(nsp, 'say') as say:
                self.assertEqual(nsp.packed_romfs(root, root, self.title), nsp.rfs.source(root))
            say.assert_not_called()


class GroDefaults(unittest.TestCase):
    title = 0x010092A00D43C000
    directory = 'Content/Talos'
    preset = 'Content/Talos/Config/example.cfg'
    overlay = 'Content/Talos/99_defaults.gro'

    def image(self, root, configs):
        source = root / 'source'
        (source / self.directory).mkdir(parents=True)
        for name, config in configs.items():
            with ZipFile(source / self.directory / name, 'w') as archive:
                archive.writestr(self.preset, config)
                archive.writestr('other', b'unchanged')
        image = root / 'RomFS.img'
        romfs_image.pack(source, image)
        profile = root / 'dm/games' / f'{self.title:016X}'
        profile.mkdir(parents=True)
        (profile / 'gro_defaults.tsv').write_text(f'{self.overlay}\n{self.preset}\tmen_iMaxAllowedFPS\t60\n')
        return nsp.rfs.Path(image)

    def test_uses_latest_preset_and_stages_only_the_named_assignment(self):
        config = b'other = 33;\r\n men_iMaxAllowedFPS\t= 33; -- menu\r\n'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stock = self.image(root, {'00_base.gro': b'men_iMaxAllowedFPS = 30;', '50_update.gro': config})
            update = f'{self.directory}/50_update.gro'
            original = (stock / update).read_bytes()
            packed = nsp.packed_romfs(root, root, self.title)
            self.assertEqual((stock / update).read_bytes(), original)
            self.assertFalse((stock / self.overlay).exists())
            with ZipFile(BytesIO((packed / self.overlay).read_bytes())) as archive:
                self.assertEqual(archive.namelist(), [self.preset])
                self.assertEqual(archive.read(self.preset), config.replace(b'= 33; -- menu', b'= 60; -- menu'))
            identity = romfs_image.file_identity(packed)
            self.assertEqual(nsp.packed_romfs(root, root, self.title), packed)
            self.assertEqual(romfs_image.file_identity(packed), identity)

    def test_ambiguous_assignment_or_higher_priority_archive_keeps_stock(self):
        cfg = b'men_iMaxAllowedFPS = 33;\n'
        cases = {'00_base.gro': cfg + cfg, 'zz_custom.gro': cfg}
        for name, config in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                stock = self.image(root, {name: config})
                with mock.patch.object(nsp, 'say') as say:
                    self.assertEqual(nsp.packed_romfs(root, root, self.title), stock)
                self.assertIn('Using the original game image', say.call_args.args[0])
                self.assertFalse((root / 'RomFS.defaults.img').exists())


class UE3Defaults(unittest.TestCase):
    title = 0x0100E870163CA000
    directory = 'BmGame/CookedSwitch'

    @staticmethod
    def archive(rate, *, wide=False, duplicate=False):
        def count(n): return struct.pack('<i', n)

        def string(value):
            encoded = (value + '\0').encode('utf-16-le' if wide else 'latin-1')
            return count(-len(encoded) // 2 if wide else len(encoded)) + encoded

        field = string('MaxSmoothedFrameRate') + string(rate)
        return (count(1) + string(r'..\BmGame\Config\Switch-BmEngine.ini') + count(2)
                + string('Engine.Unrelated') + count(1) + string('MaxSmoothedFrameRate') + string('30')
                + string('Engine.GameEngine') + count(2 if duplicate else 1) + field * (2 if duplicate else 1))

    def image(self, root, english):
        source = root / 'source'
        directory = source / self.directory
        directory.mkdir(parents=True)
        (directory / 'Coalesced_DEU.bin').write_bytes(self.archive('30', wide=True))
        (directory / 'Coalesced_INT.bin').write_bytes(english)
        (directory / 'other.bin').write_bytes(b'other')
        romfs_image.pack(source, root / 'RomFS.img')

    def test_pack_all_localizations_and_reuse_the_result(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            self.image(root, self.archive('30'))
            image = nsp.packed_romfs(REPO, root, self.title)
            stock = nsp.rfs.source(root)
            self.assertNotEqual(image, stock)
            for language, wide in (('DEU', True), ('INT', False)):
                path = f'{self.directory}/Coalesced_{language}.bin'
                self.assertEqual((image / path).read_bytes(), self.archive('60', wide=wide))
                self.assertEqual((stock / path).read_bytes(), self.archive('30', wide=wide))
            self.assertEqual((image / self.directory / 'other.bin').read_bytes(), b'other')
            with mock.patch.object(nsp.pack_dump, 'clone', side_effect=AssertionError('already staged')):
                self.assertEqual(nsp.packed_romfs(REPO, root, self.title), image)

    def test_unknown_or_malformed_localization_keeps_the_original_image(self):
        for english in (self.archive('28'), self.archive('30', duplicate=True), self.archive('30')[:-1]):
            with self.subTest(english=english), tempfile.TemporaryDirectory() as t:
                root = Path(t)
                self.image(root, english)
                with mock.patch.object(nsp, 'say') as say:
                    self.assertEqual(nsp.packed_romfs(REPO, root, self.title), nsp.rfs.source(root))
                self.assertIn('Coalesced_INT.bin', say.call_args.args[0])
                self.assertFalse((root / 'RomFS.defaults.img').exists())


class UpgradeSplit(unittest.TestCase):
    title = 0x04007EF00011E001

    @staticmethod
    def _pack_tree(root, dst, files):
        src = root / f'_src_{dst.stem}'
        for rel, data in files.items():
            p = src / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        romfs_image.pack(src, dst)
        return dst

    def test_splits_flattened_upgrade_nup_and_reuses_outputs(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            game = root / 'v0'
            game.mkdir()
            self._pack_tree(root, game / 'RomFS.img', {
                'System/Version.txt': b'1.9.0',
                '.nrr/AllDll.Nin_Ounce_NVN2.nrr': b'NRR0' + bytes(60),
                'Pack/Bootup.pack': b'base',
            })
            aoc3 = self._pack_tree(root, root / '3.img', {
                'System/AoCUpgradeVersion.txt': b'17',
                'Model/TexH.sbyml': b'texh',
            })
            with mock.patch.object(nsp, 'say'):
                stub, keep_base = nsp.stage_upgrade_split(game, self.title, [aoc3])
            self.assertIsNotNone(stub)
            self.assertFalse(keep_base)
            self.assertEqual(Path(stub), game / 'RomFS.upgrade_stub.img')
            self.assertTrue((stub / '.nrr/AllDll.Nin_Ounce_NVN2.nrr').is_file())
            self.assertFalse((stub / 'System/Version.txt').exists())
            prog0 = game / nsp.pack_nup.PROGRAMS / '0.img'
            self.assertTrue(prog0.is_file())
            self.assertTrue((nsp.rfs.Path(prog0) / 'System/Version.txt').is_file())
            self.assertTrue((nsp.rfs.source(game) / 'System/Version.txt').is_file())
            # Repeat call (including on an existing build folder) reuses both outputs without re-cloning.
            with mock.patch.object(nsp.pack_dump, 'clone', side_effect=AssertionError('should reuse')), \
                 mock.patch.object(nsp, 'say'):
                self.assertEqual(nsp.stage_upgrade_split(game, self.title, [aoc3]), (stub, False))

    def test_skips_native_two_program_and_game_card_layouts(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            aoc3 = self._pack_tree(root, root / '3.img', {'System/AoCUpgradeVersion.txt': b'17'})
            # Native 2-program layout: native romfs_programs/0.img without .staged marker.
            g2 = root / 'two_prog'
            (g2 / nsp.pack_nup.PROGRAMS).mkdir(parents=True)
            self._pack_tree(root, g2 / 'RomFS.img', {'System/Version.txt': b'1.9.0', '.nrr/a.nrr': b'NRR0'})
            (g2 / nsp.pack_nup.PROGRAMS / '0.img').write_bytes(b'native')
            self.assertEqual(nsp.stage_upgrade_split(g2, self.title, [aoc3]), (None, False))
            # Game Card merged layout: Model/TexH.sbyml already present in RomFS.img.
            gc = root / 'card'
            gc.mkdir()
            self._pack_tree(root, gc / 'RomFS.img', {'System/Version.txt': b'1.9.0', '.nrr/a.nrr': b'NRR0', 'Model/TexH.sbyml': b'card'})
            self.assertEqual(nsp.stage_upgrade_split(gc, self.title, [aoc3]), (None, False))
            # Program 0 title ID: never split.
            self.assertEqual(nsp.stage_upgrade_split(gc, 0x01007EF00011E000, [aoc3]), (None, False))

    def test_splits_flattened_address_table_nup_with_region_lang_mask_stub(self):
        title, marker = 0x040015100B514001, 'System/RegionLangMask.txt'
        address_table = 'System/AddressTable/Product.120.Nin_NX_NVN.atbl.byml.zs'
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            game = root / 'v0'
            game.mkdir()
            self._pack_tree(root, game / 'RomFS.img', {
                marker: bytes(144),
                address_table: b'switch 1 address table',
                'System/HeapSize/Product.Nin_NX_NVN.HeapDef.byml.zs': b'switch 1 heap sizes',
                'Effect/Common.bfsha.zs': b'x' * 512,
            })
            aoc1 = self._pack_tree(root, root / '1.img', {
                'System/AocUpgradeVersion.txt': b'3',
                'System/HeapSize/Product.Nin_Ounce_NVN2.HeapDef.byml.zs': b'switch 2 heap sizes',
            })
            with mock.patch.object(nsp, 'say'):
                stub, keep_base = nsp.stage_upgrade_split(game, title, [aoc1])
            self.assertIsNotNone(stub)
            self.assertTrue(keep_base)
            self.assertEqual(Path(stub), game / 'RomFS.upgrade_stub.img')
            self.assertEqual(sorted(p.relative_to(stub).as_posix() for p in stub.rglob('*') if p.is_file()), [marker])
            self.assertEqual((stub / marker).read_bytes(), bytes(144))
            prog0 = game / nsp.pack_nup.PROGRAMS / '0.img'
            self.assertTrue(prog0.is_file())
            self.assertTrue((nsp.rfs.Path(prog0) / address_table).is_file())
            self.assertTrue((nsp.rfs.source(game) / 'System/AddressTable').is_dir())
            # Repeat call (including on an existing build folder) reuses both outputs without re-cloning.
            with mock.patch.object(nsp.pack_dump, 'clone', side_effect=AssertionError('should reuse')), \
                 mock.patch.object(nsp, 'say'):
                self.assertEqual(nsp.stage_upgrade_split(game, title, [aoc1]), (stub, True))
            # Provisional profiles whose romfs_marker was the largest base file reconcile to the stub's RegionLangMask.txt.
            pdir = root / f'{title:016X}'
            pdir.mkdir()
            (pdir / 'game.tsv').write_text(
                f'title_id\t{title:016X}\nprogram_id\t{title:016X}\nmodules\tmain\nromfs_marker\tEffect/Common.bfsha.zs\n',
                encoding='utf-8',
            )
            with mock.patch.object(nsp, 'say'):
                g = nsp.reconcile_provisional_marker(nsp.gamemod.Game(pdir), stub)
            self.assertEqual(g.get('romfs_marker'), marker)

    def test_address_table_split_skips_layouts_that_need_no_split(self):
        title, marker = 0x040015100B514001, 'System/RegionLangMask.txt'
        switch2_heap = 'System/HeapSize/Product.Nin_Ounce_NVN2.HeapDef.byml.zs'
        base = {marker: bytes(144), 'System/AddressTable/Product.120.Nin_NX_NVN.atbl.byml.zs': b'switch 1 address table',
                'System/HeapSize/Product.Nin_NX_NVN.HeapDef.byml.zs': b'switch 1 heap sizes', 'Effect/Common.bfsha.zs': b'shaders'}
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            aoc1 = self._pack_tree(root, root / '1.img', {'System/AocUpgradeVersion.txt': b'3', switch2_heap: b'switch 2 heap sizes'})
            def layout(name, files):   # a version folder holding files in its RomFS.img; each packs from a source folder of its own (_pack_tree names it after the image, which they all share)
                game = root / name / 'v0'
                game.mkdir(parents=True)
                self._pack_tree(root / name, game / 'RomFS.img', files)
                return game
            # The add-on merged into the base: nothing apart to mount.
            self.assertEqual(nsp.stage_upgrade_split(layout('merged', {**base, 'System/AocUpgradeVersion.txt': b'3'}), title, [aoc1]), (None, False))
            # The flattened image already holds every file of the add-on's address table and heap sizes.
            self.assertEqual(nsp.stage_upgrade_split(layout('has_switch2_files', {**base, switch2_heap: b'switch 2 heap sizes'}), title, [aoc1]), (None, False))
            # Program 0's title ID, then a native two-program layout (native romfs_programs/0.img without the .staged mark).
            game = layout('flattened', base)
            self.assertEqual(nsp.stage_upgrade_split(game, 0x010015100B514000, [aoc1]), (None, False))
            (game / nsp.pack_nup.PROGRAMS).mkdir()
            (game / nsp.pack_nup.PROGRAMS / '0.img').write_bytes(b'native')
            self.assertEqual(nsp.stage_upgrade_split(game, title, [aoc1]), (None, False))
            # Missing System/AddressTable or missing System/RegionLangMask.txt.
            self.assertEqual(nsp.stage_upgrade_split(layout('no_address_table', {marker: bytes(144), 'Effect/Common.bfsha.zs': b'shaders'}), title, [aoc1]), (None, False))
            no_mask = {k: v for k, v in base.items() if k != marker}
            self.assertEqual(nsp.stage_upgrade_split(layout('no_mask', no_mask), title, [aoc1]), (None, False))
            # An add-on whose only file apart is under System/AddressTable is the upgrade add-on too.
            aoc2 = self._pack_tree(root, root / '2.img', {'System/AocUpgradeVersion.txt': b'3', 'System/AddressTable/Product.121.Nin_Ounce_NVN2.atbl.byml.zs': b'switch 2 address table'})
            with mock.patch.object(nsp, 'say'):
                stub, keep_base = nsp.stage_upgrade_split(layout('flattened_table_apart', base), title, [aoc2])
            self.assertIsNotNone(stub)
            self.assertTrue(keep_base)
            # The Breath of the Wild shape keeps its .nrr-only branch with keep_base_shaders=False.
            botw = layout('breath_of_the_wild', {'System/Version.txt': b'1.9.0', '.nrr/a.nrr': b'NRR0'})
            aoc3 = self._pack_tree(root, root / '3.img', {'System/AoCUpgradeVersion.txt': b'17'})
            with mock.patch.object(nsp, 'say'):
                botw_stub, botw_keep = nsp.stage_upgrade_split(botw, self.title, [aoc3])
            self.assertIsNotNone(botw_stub)
            self.assertFalse(botw_keep)


if __name__ == '__main__':
    unittest.main()
