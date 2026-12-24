"""NSP script Mac app (scripts/build_ipa_from_nsp.py --platform mac-app, dm/mac/pack_app.py, dm/mac/launcher.c): the bundle's layout, Info.plist and ad-hoc signature without the hardened
runtime; the launcher's environment for the host (the bundle's files, the save, temporary files and log in the player's Library), the previous log kept, environment files, the host's exit
code returned and SIGTERM forwarded to it, an alert when the game data is missing; the script's options and its pack_app.py command line; --seen-shaders' keys and partial library.
No game files, keys or Xcode needed: a stand-in host compiled here records what it was given (temporary files only in a temporary folder)."""
import argparse
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid
from unittest import mock
import zlib

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / 'scripts/build_ipa_from_nsp.py'
spec = importlib.util.spec_from_file_location('build_ipa_from_nsp', SCRIPT)
nsp = importlib.util.module_from_spec(spec); spec.loader.exec_module(nsp)
spec = importlib.util.spec_from_file_location('pack_app', REPO / 'dm/mac/pack_app.py')
pack_app = importlib.util.module_from_spec(spec); spec.loader.exec_module(pack_app)
TID = '01008CF01BAAC000'
TEST_ROOT = Path(os.environ.get('NXNATIVE_TEST_ROOT', tempfile.gettempdir()))

def module_with_import(name, defined=False):
    """Minimal rewritten module with one dynamic symbol for packer capability checks."""
    image = bytearray(256)
    struct.pack_into('<I', image, 4, 16)
    struct.pack_into('<4si', image, 16, b'MOD0', 16)
    struct.pack_into('<qQqQqQ', image, 32, 6, 80, 5, 128, 0, 0)
    struct.pack_into('<IBBHQQ', image, 104, 1, 0x10, 0, int(defined), 0, 0)
    name = name.encode() + b'\0'
    image[129:129 + len(name)] = name
    return image


HOST_C = r'''#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
extern char **environ;
static void term(int s) { (void)s; _exit(3); }
int main(int argc, char **argv) {
    char p[1024]; snprintf(p, sizeof p, "%s/host_run.txt", getenv("HOME")); FILE *f = fopen(p, "w");
    for (char **e = environ; *e; e++) fprintf(f, "%s\n", *e);
    for (int i = 0; i < argc; i++) fprintf(f, "argv%d=%s\n", i, argv[i]);
    char cwd[1024]; fprintf(f, "cwd=%s\n", getcwd(cwd, sizeof cwd)); fclose(f);
    printf("standin host output\n"); fflush(stdout);
    if (getenv("STANDIN_MISSING")) {   // what the real host does for a shader its library lacks (nvn_mtl.m, t_missing_keys): the red line, and the key in the list the launcher names
        printf("[dm] [nvn-mtl] [RED] shader %s (pixel) failed to load: build the shaders\n", getenv("STANDIN_MISSING")); fflush(stdout);
        if (getenv("DM_NVN_MISSING_KEYS")) { FILE *m = fopen(getenv("DM_NVN_MISSING_KEYS"), "a"); if (m) { fprintf(m, "%s\n", getenv("STANDIN_MISSING")); fclose(m); } }
    }
    if (getenv("STANDIN_WAIT")) { signal(SIGTERM, term); for (;;) pause(); }
    return 7;
}
'''


class Copy(unittest.TestCase):
    def test_argument_budget(self):
        # A small exec limit exercises long, multibyte paths and a large inherited environment without thousands of files.
        srcs = [Path('/shader build') / ('\u00e9' * 80) / f'{i}_b.metallib' for i in range(100)]
        dst = Path('/Game.app/Contents/Resources/msl/b-0123456789ab')
        env = {'PACK_APP_TEST': 'x' * 4096}
        for clone in (False, True):
            with self.subTest(clone=clone), mock.patch.dict(os.environ, env, clear=True), mock.patch.object(os, 'sysconf', return_value=8192), mock.patch.object(pack_app, 'run') as run:
                pack_app.copy(iter(srcs), dst, clone)
                self.assertGreater(run.call_count, 1)
                copied = []
                flags = ['/bin/cp', '-R'] + (['-c'] if clone else ['-X'])   # a clone keeps the attributes, a copy leaves them out (cp rejects -c -X)
                for call in run.call_args_list:
                    cmd = call.args[0]
                    self.assertEqual(cmd[:len(flags)], flags); self.assertEqual(cmd[-1], dst)
                    copied.extend(cmd[len(flags):-1])
                    size = sum(len(os.fsencode(p)) + 1 for p in cmd) + sum(len(os.fsencode(f'{k}={v}')) + 1 for k, v in env.items())
                    self.assertLess(size, 8192)
                self.assertEqual(copied, srcs)

    def test_no_room_for_source(self):
        with mock.patch.object(os, 'sysconf', return_value=4096), mock.patch.dict(os.environ, {'PACK_APP_TEST': 'x' * 4096}, clear=True), mock.patch.object(pack_app, 'run') as run:
            with self.assertRaisesRegex(SystemExit, 'copy arguments exceed ARG_MAX'):
                pack_app.copy([Path('/source.metallib')], Path('/out'), False)
            run.assert_not_called()

    @unittest.skipUnless(sys.platform == 'darwin', 'exercises the macOS exec limit')
    def test_long_paths(self):
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as tmp:
            src = Path(tmp) / ('a' * 200) / ('b' * 200) / ('c' * 200); src.mkdir(parents=True)
            dst = Path(tmp) / 'out'; dst.mkdir()
            files = [src / f'{i:04d}_b.metallib' for i in range(2000)]
            for p in files: p.write_bytes(p.name.encode())
            self.assertGreater(sum(len(os.fsencode(p)) + 1 for p in files), os.sysconf('SC_ARG_MAX'))
            pack_app.copy(files, dst, False)
            self.assertEqual(sorted(p.name for p in dst.iterdir()), [p.name for p in files])
            for p in files: self.assertEqual((dst / p.name).read_bytes(), p.name.encode())


@unittest.skipUnless(sys.platform == 'darwin', 'uses macOS atomic bundle replacement')
class CloneProbe(unittest.TestCase):
    """can_clone with the real clonefile: a RomFS image is one file (os.walk of a file yields nothing), a folder is probed by its first file."""
    def test_image_and_folder(self):
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as t:
            t = Path(t)
            for d in ('romfs/sub', 'empty', 'app'): (t / d).mkdir(parents=True)
            (t / 'romfs.img').write_bytes(b'DMROMFS1'); (t / 'romfs/sub/file').write_bytes(b'file')
            if not pack_app.can_clone(t / 'romfs', t / 'app'): self.skipTest(f'no APFS clones in {TEST_ROOT}')
            self.assertTrue(pack_app.can_clone(t / 'romfs.img', t / 'app'))
            self.assertFalse(pack_app.can_clone(t / 'empty', t / 'app'))
            self.assertEqual(sorted(p.name for p in (t / 'app').iterdir()), [])   # no probe left behind


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('sips') and shutil.which('iconutil'), 'needs macOS (sips, iconutil)')
class Icon(unittest.TestCase):
    """make_icns with the real sips and iconutil: an icon sips cannot convert stops the pack naming that icon, with what sips said, whether sips fails (a file that is not an image),
    exits 0 without writing anything (an empty file), or cannot be started."""
    def setUp(self):
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=TEST_ROOT)); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.out = self.tmp / 'AppIcon.icns'

    def refused(self, icon, said):
        with self.assertRaises(SystemExit) as e: pack_app.make_icns(str(icon), self.out)
        self.assertIn(f'sips: cannot convert the icon {icon} ({said}', str(e.exception))
        self.assertIn('--icon', str(e.exception))   # what the user can do
        self.assertFalse(self.out.exists())
        self.assertEqual([p.name for p in self.tmp.iterdir()], [icon.name])   # no iconset left behind

    def test_not_an_image(self):   # sips exits 13
        bad = self.tmp / 'icon.jpg'; bad.write_text('not an image')
        self.refused(bad, 'Error: Cannot extract image from file.')

    def test_empty(self):   # sips warns and exits 0 without an output; iconutil then failed on the temporary iconset, which named neither the icon nor sips
        empty = self.tmp / 'icon.jpg'; empty.write_bytes(b'')
        self.refused(empty, f'Warning: {empty} not a valid file - skipping')

    def test_sips_cannot_start(self):
        bad = self.tmp / 'icon.jpg'; bad.write_text('not an image')
        with mock.patch.object(pack_app.subprocess, 'run', side_effect=FileNotFoundError(errno.ENOENT, 'No such file or directory', 'sips')):
            self.refused(bad, "[Errno 2] No such file or directory: 'sips'")

    def test_empty_output_and_stdout_fallback(self):
        bad = self.tmp / 'icon.jpg'; bad.write_text('not an image')
        def empty_out(cmd, **kw):
            Path(cmd[cmd.index('--out') + 1]).write_bytes(b'')
            return subprocess.CompletedProcess(cmd, 0, stdout='Warning: wrote empty file\n', stderr='   \n')
        with mock.patch.object(pack_app.subprocess, 'run', side_effect=empty_out):
            self.refused(bad, 'Warning: wrote empty file')

    def test_non_square_is_centre_cropped(self):   # portrait and landscape covers: margins are cropped away, not stretched into the icon
        def make_png(w, h, color):
            def chunk(kind, data): return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
            rows = b''.join(b'\0' + b''.join(bytes(color(x, y)) for x in range(w)) for y in range(h))
            return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')
        cases = (
            ('portrait', 80, 120, lambda x, y: (0, 255, 0) if 20 <= y < 100 else (255, 0, 0)),
            ('landscape', 120, 80, lambda x, y: (0, 255, 0) if 20 <= x < 100 else (255, 0, 0)),
        )
        points = ((8, 8), (512, 512), (1015, 1015), (8, 1015), (1015, 8))
        for label, w, h, color in cases:
            with self.subTest(label=label):
                icon = self.tmp / f'{label}.png'
                icon.write_bytes(make_png(w, h, color))
                out = self.tmp / f'{label}.icns'
                pack_app.make_icns(str(icon), out)
                iconset = self.tmp / f'{label}.iconset'
                subprocess.run(['iconutil', '-c', 'iconset', out, '-o', iconset], check=True, capture_output=True)
                member = iconset / 'icon_512x512@2x.png'
                said = subprocess.run(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', member], check=True, capture_output=True, text=True).stdout
                self.assertEqual(re.findall(r'pixel(?:Width|Height): (\d+)', said), ['1024', '1024'])
                bmp = self.tmp / f'{label}.bmp'
                subprocess.run(['sips', '-s', 'format', 'bmp', member, '--out', bmp], check=True, capture_output=True)
                data = bmp.read_bytes()
                off = struct.unpack_from('<I', data, 10)[0]
                bw, bh = struct.unpack_from('<ii', data, 18)
                ch = struct.unpack_from('<H', data, 28)[0] // 8
                stride = ((bw * ch + 3) // 4) * 4
                pixels = [(data[off + ((bh - 1 - y) if bh > 0 else y) * stride + x * ch + 2],
                           data[off + ((bh - 1 - y) if bh > 0 else y) * stride + x * ch + 1],
                           data[off + ((bh - 1 - y) if bh > 0 else y) * stride + x * ch]) for x, y in points]
                self.assertEqual(pixels, [(0, 255, 0)] * len(points))

    def test_image(self):
        icon = self.tmp / 'icon.jpg'
        subprocess.run(['sips', '-s', 'format', 'jpeg', '-z', '256', '256', '/System/Library/CoreServices/CoreTypes.bundle/Contents/Resources/GenericApplicationIcon.icns',
                        '--out', icon], check=True, capture_output=True)
        pack_app.make_icns(str(icon), self.out)
        self.assertEqual(self.out.read_bytes()[:4], b'icns')


class PreserveAppUpdate(unittest.TestCase):
    def setUp(self):
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix='preserve-app-', dir=TEST_ROOT))
        self.addCleanup(shutil.rmtree, self.tmp)
        self.out, self.stage = self.tmp / 'Game.app', self.tmp / 'Game.app.partial'
        for app, host in ((self.out, b'old'), (self.stage, b'new')):
            bundle = app / 'Contents/PlugIns/GameData.bundle/Contents/Resources'
            bundle.mkdir(parents=True)
            (bundle / 'large.img').write_bytes(b'game data')
            (app / 'Contents/MacOS').mkdir()
            (app / 'Contents/MacOS/dmhost').write_bytes(host)
            seal = app / 'Contents/_CodeSignature/CodeResources'
            seal.parent.mkdir()
            seal.write_bytes(plistlib.dumps({'files2': {'PlugIns/GameData.bundle': {'cdhash': b'unchanged'}}}))

    def test_keeps_app_and_bundle_inodes_and_undoes_the_update(self):
        image = 'Contents/PlugIns/GameData.bundle/Contents/Resources/large.img'
        app_ino, file_ino = self.out.stat().st_ino, (self.out / image).stat().st_ino
        with mock.patch.object(pack_app, 'run') as run:
            undo, backup = pack_app.preserve_update(self.stage, self.out, Path('/usr/bin/codesign'), {'GameData'})
        run.assert_called_once_with([Path('/usr/bin/codesign'), '--verify', '--strict', self.out])
        self.assertEqual(self.out.stat().st_ino, app_ino)
        self.assertEqual((self.out / image).stat().st_ino, file_ino)
        self.assertEqual((self.out / 'Contents/MacOS/dmhost').read_bytes(), b'new')
        undo()
        self.assertEqual((self.out / 'Contents/MacOS/dmhost').read_bytes(), b'old')
        self.assertEqual((self.stage / 'Contents/MacOS/dmhost').read_bytes(), b'new')
        self.assertFalse(backup.exists())

    def test_unvalidated_nested_bundle_is_replaced_despite_matching_code_hash(self):
        for app in (self.out, self.stage):
            shader = app / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/lib'
            shader.parent.mkdir(parents=True)
            shader.write_bytes(b'same')
            seal = app / 'Contents/_CodeSignature/CodeResources'
            entries = plistlib.loads(seal.read_bytes())
            entries['files2']['PlugIns/ShaderLibraries.bundle'] = {'cdhash': b'same-shader'}
            seal.write_bytes(plistlib.dumps(entries))
        shader = self.out / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/lib'
        old_inode = shader.stat().st_ino
        with mock.patch.object(pack_app, 'run'):
            undo, backup = pack_app.preserve_update(self.stage, self.out, Path('/usr/bin/codesign'), {'GameData'})
        self.assertNotEqual(shader.stat().st_ino, old_inode)
        undo()
        self.assertEqual(shader.stat().st_ino, old_inode)
        self.assertFalse(backup.exists())

    def test_signature_failure_uses_atomic_swap_after_restoring_both_apps(self):
        with mock.patch.object(pack_app, 'run', side_effect=SystemExit('invalid signature')):
            self.assertIsNone(pack_app.preserve_update(self.stage, self.out, Path('/usr/bin/codesign'), {'GameData'}))
        self.assertEqual((self.out / 'Contents/MacOS/dmhost').read_bytes(), b'old')
        self.assertEqual((self.stage / 'Contents/MacOS/dmhost').read_bytes(), b'new')

    def test_failed_rename_restores_the_installed_app(self):
        original = os.rename
        failed = self.stage / 'Contents/MacOS/dmhost'
        def rename(src, dst):
            if Path(src) == failed: raise OSError(errno.EIO, 'move failed')
            return original(src, dst)
        with mock.patch.object(os, 'rename', rename):
            with self.assertRaisesRegex(OSError, 'move failed'):
                pack_app.preserve_update(self.stage, self.out, Path('/usr/bin/codesign'), {'GameData'})
        self.assertEqual((self.out / 'Contents/MacOS/dmhost').read_bytes(), b'old')
        self.assertEqual((self.stage / 'Contents/MacOS/dmhost').read_bytes(), b'new')

    def test_without_matching_nested_seal_uses_atomic_swap(self):
        (self.out / 'Contents/_CodeSignature/CodeResources').unlink()
        with mock.patch.object(pack_app, 'run') as run:
            self.assertIsNone(pack_app.preserve_update(self.stage, self.out, Path('/usr/bin/codesign'), {'GameData'}))
        run.assert_not_called()


class PackReuse(unittest.TestCase):
    """Call the real pack entry point; only external compiler, icon and signing tools are faked. No host is run."""
    def setUp(self):
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(prefix='pack-reuse-', dir=TEST_ROOT)).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        t = self.tmp
        for d in ('patched', 'romfs/empty', 'msl', 'profile', 'font', 'aoc/1', 'pso', 'bin', 'sdk', 'source', 'host', 'tools', 'ios/Sources'):
            (t / d).mkdir(parents=True)
        files = {
            'dmhost': b'host', 'patched/main.patched.bin': b'code', 'patched/main.fixups.tsv': b'fixups',
            'patched/main.gates.tsv': b'gates', 'patched/main.cuts.tsv': b'cuts', 'patched/main.obs.tsv': b'obs', 'patched/nro.tsv': b'nro',
            'romfs/marker': b'game', 'msl/k.metallib': b'lib', 'msl/k.json': b'{}', 'msl/inputs.tsv': b'stamp',
            'font/nintendo_ext.ttf': b'font', 'aoc/1/data': b'dlc', 'pso/gpu.mtl4a': b'archive',
            'pso/prebuilt.tsv': b'prebuilt', 'pso/rest_pairs.tsv': b'rest', 'pso/archive.tsv': b'index',
            'pso/gpu-prewarm-00.mtl4a': b'bases', 'pso/gpu-prewarm-00.keys': b'DMPSOIX1', 'pso/prewarm.tsv': b'stamp',   # --prebake's files and their index
            'env.txt': b'DM_TEST=1', 'split.tsv': b'split', 'icon.jpg': b'jpeg', 'source/launcher.c': b'launcher',
            'host/romfs_image.h': b'validator', 'host/save_sync.c': b'sync', 'host/save_sync.h': b'sync api', 'host/save_sync_apple.m': b'apple sync', 'host/session_events.c': b'events', 'host/session_events.h': b'events api', 'tools/romfs.py': b'reader', 'tools/nso_syms.py': b'symbols',
            'source/Launcher.swift': b'window', 'ios/Sources/LauncherSettings.swift': b'model', 'ios/Sources/LauncherRow.swift': b'rows', 'ios/Sources/LauncherUsers.swift': b'users', 'ios/Sources/SaveSyncReport.swift': b'report',
            'ios/Sources/PrewarmUpload.swift': b'upload',
        }
        for n in pack_app.TABLES: files['profile/' + n] = n.encode()
        for n, content in files.items(): (t / n).write_bytes(content)
        # launcher_sources() is the reuse key's list. A name this fixture already wrote keeps that local stub; anything else is copied from the checkout, including a unit or header added later.
        dm = pack_app.HERE.parent
        for src in pack_app.launcher_sources():
            dest = t / 'source' / src.relative_to(pack_app.HERE) if src.is_relative_to(pack_app.HERE) else t / src.relative_to(dm)
            if not dest.exists(): dest.parent.mkdir(parents=True, exist_ok=True); dest.write_bytes(src.read_bytes())
        for tool in ('clang', 'swiftc', 'codesign', 'other-codesign'):
            (t / 'bin' / tool).write_text('fake ' + tool); (t / 'bin' / tool).chmod(0o755)
        self.args = pack_app.parse([str(t / 'Game.app'), '--host', str(t / 'dmhost'), '--patched', str(t / 'patched'),
                                   '--romfs', str(t / 'romfs'), '--msl', str(t / 'msl'), '--tables', str(t / 'profile'), '--font', str(t / 'font'),
                                   '--aoc', str(t / 'aoc'), '--pso', str(t / 'pso'), '--pso-pairs', str(t / 'split.tsv'), '--env-file', str(t / 'env.txt'),
                                   '--title-id', TID, '--name', 'Test Game', '--marker', 'marker', '--icon', str(t / 'icon.jpg')])
        self.commands = []
        self.clang_version, self.swiftc_version, self.sdk_version = 'clang fixture 1', 'swiftc fixture 1', '27.0'
        self.clang, self.swiftc, self.sdk = t / 'bin/clang', t / 'bin/swiftc', t / 'sdk'
        self.codesign = t / 'bin/codesign'
        self.failed_tool = None
        self.icon_dims = (256, 256)
        real_run, real_which = pack_app.run, shutil.which
        def fake_run(cmd):
            cmd = [str(c) for c in cmd]; self.commands.append(cmd)
            name = Path(cmd[0]).name
            if self.failed_tool == name and (name not in ('clang', 'swiftc') or '-o' in cmd): raise SystemExit('fixture ' + name + ' failed')
            if name == 'otool': return 'cmd LC_BUILD_VERSION\n minos 14.0\n'
            if name == 'xcrun':
                if '--find' in cmd: return str(self.swiftc if 'swiftc' in cmd else self.clang) + '\n'
                if '--show-sdk-path' in cmd: return str(self.sdk) + '\n'
                if '--show-sdk-version' in cmd: return self.sdk_version + '\n'
                if 'clang' in cmd: name = 'clang'
            if name in ('clang', 'swiftc'):
                if '--version' in cmd: return (self.clang_version if name == 'clang' else self.swiftc_version) + '\n'
                out = Path(cmd[cmd.index('-o') + 1]); out.write_bytes(b'fake ' + name.encode()); out.chmod(0o755); return ''
            if name in ('codesign', 'other-codesign'): return ''
            if name == 'sips':
                if '-g' in cmd: return f'{cmd[-1]}\n  pixelWidth: {self.icon_dims[0]}\n  pixelHeight: {self.icon_dims[1]}\n'
                Path(cmd[cmd.index('--out') + 1]).write_bytes(b'png'); return ''
            if name == 'iconutil': Path(cmd[cmd.index('-o') + 1]).write_bytes(b'icns'); return ''
            return real_run(cmd)
        def which(name): return str(self.codesign) if name == 'codesign' else real_which(name)
        def icon_png(jpg, png, *ops, src=None): fake_run(['sips', '-s', 'format', 'png', *map(str, ops), src or jpg, '--out', png])
        for patch in (mock.patch.object(pack_app, 'run', fake_run), mock.patch.object(pack_app, 'icon_png', icon_png), mock.patch.object(pack_app, 'HERE', t / 'source'),
                      mock.patch.object(pack_app, 'can_clone', return_value=False), mock.patch.object(shutil, 'which', which)):
            patch.start(); self.addCleanup(patch.stop)
        self.clone = pack_app.can_clone

    def pack(self):
        self.commands.clear(); self.clone.reset_mock()
        with contextlib.redirect_stdout(io.StringIO()) as output: pack_app.pack(self.args)
        return output.getvalue()

    @property
    def key(self): return Path(self.args.out + '.key')

    def assert_reused(self):
        self.assertEqual(self.pack(), f'app: {Path(self.args.out).resolve()}, reused (inputs unchanged)\n')
        self.clone.assert_not_called()
        self.assertFalse(any('-o' in c or '--sign' in c or c[0] == '/bin/cp' for c in self.commands))

    def assert_repacked(self):
        self.assertNotIn('reused (inputs unchanged)', self.pack())
        self.assertTrue(any('--sign' in c for c in self.commands))
        self.assertTrue(self.key.is_file())

    def test_the_record_can_live_in_the_build_folder(self):
        # --key (the NSP script: <build folder>/app/<name>.app.key): the apps' folder holds only the app, and a record left beside the app by an earlier pack moves there,
        # so the first pack with --key still reuses the app instead of signing every bundle again
        self.pack(); beside = self.key; self.assertTrue(beside.is_file())
        Path(self.args.out + '.key.replaced').write_text(beside.read_text())
        moved = self.tmp / 'build/app/Game.app.key'
        self.args.key = str(moved)
        self.assert_reused()
        self.assertTrue(moved.is_file())
        self.assertFalse(beside.exists()); self.assertFalse(Path(self.args.out + '.key.replaced').exists())
        self.assertTrue(Path(str(moved) + '.replaced').is_file())
        (self.tmp / 'dmhost').write_bytes(b'other host')
        self.assertNotIn('reused (inputs unchanged)', self.pack())
        self.assertTrue(moved.is_file()); self.assertFalse(beside.exists())   # a new pack writes it there, not beside the app
        self.assertEqual(sorted(p.name for p in Path(self.args.out).parent.iterdir() if p.name.startswith('Game.app')), ['Game.app'])

    def test_save_sync_choice_capability(self):
        self.args.settings = None
        info = pack_app.info_plist(self.args, '26.6', False)
        self.assertIs(type(info['DMSaveSyncChoice']), int)
        self.assertEqual(info['DMSaveSyncChoice'], 1)   # the host follows DM_SAVE_SYNC_CHOICE (docs/frontends.md, The cloud saves folder)

    def test_launcher_commands_capability(self):
        # a front end runs <launcher> --update-prewarm only for an app that lists it: an older launcher ignores the argument and starts the game (docs/frontends.md, Starting a game)
        self.args.settings = None
        self.assertEqual(pack_app.info_plist(self.args, '26.6', False)['DMLauncherCommands'], ['update-prewarm'])
        self.assertIn('"--update-prewarm"', (REPO / 'dm/mac/launcher.c').read_text())   # the command the key promises

    def test_icon_is_cut_to_its_centre_square_not_stretched(self):   # a front end's cover for a dump may be box art (302x372); square icons skip the crop
        self.icon_dims = (302, 372)
        self.pack()
        sips = [c for c in self.commands if Path(c[0]).name == 'sips' and '-g' not in c]
        crop = next(c for c in sips if '-c' in c)
        self.assertEqual(crop[crop.index('-c') + 1:crop.index('-c') + 3], ['302', '302'])
        sizes = [c for c in sips if '-z' in c]
        self.assertEqual(len(sizes), 2 * len(pack_app.ICON_SIZES))
        self.assertTrue(all(c[c.index('--out') - 1].endswith('square.png') for c in sizes))   # every size comes from the square
        # Square icon: skip -c and scale every size straight from full.png
        self.icon_dims = (256, 256)
        (self.tmp / 'icon.jpg').write_bytes(b'square icon')
        self.pack()
        sips = [c for c in self.commands if Path(c[0]).name == 'sips' and '-g' not in c]
        self.assertFalse(any('-c' in c for c in sips))
        sizes = [c for c in sips if '-z' in c]
        self.assertEqual(len(sizes), 2 * len(pack_app.ICON_SIZES))
        self.assertTrue(all(c[c.index('--out') - 1].endswith('full.png') for c in sizes))

    def test_retargeted_input_symlink_repacks(self):
        msl = self.tmp / 'msl'
        for name in ('left.metallib', 'right.metallib'): (msl / name).write_bytes(b'same library')
        link = msl / 'linked.metallib'; link.symlink_to('left.metallib')
        self.pack(); self.assert_reused()
        link.unlink(); link.symlink_to('right.metallib')
        self.assert_repacked()
        packed = Path(self.args.out) / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl/msl/linked.metallib'
        self.assertEqual(os.readlink(packed), 'right.metallib')
        self.assert_reused()

    def test_unchanged_reuses_before_partial_clone_compile_and_sign(self):
        self.pack()
        partial = Path(self.args.out + '.partial'); partial.mkdir(); (partial / 'leave').write_text('untouched')
        self.assert_reused()
        self.assertEqual((partial / 'leave').read_text(), 'untouched')

    def test_packed_shader_library_eligibility_short_circuits_and_reuses(self):
        lib = self.tmp / 'cache/b-0123456789ab'
        img = Path(pack_app.shader_lib.image_of(lib))
        img.parent.mkdir(parents=True, exist_ok=True)
        for label, contents, want in (
            ('empty', {}, []),
            ('metadata-only', {'inputs.tsv': b'stamp', '_b_build.json': b'{}', 'k_b.json': b'{}', 'k_b.metal': b'src'}, []),
            ('hidden-and-temp-metallibs', {'.hidden_b.metallib': b'x', 'k.tmp-1_b.metallib': b'x', 'k_b.metallib.tmp': b'x'}, []),
            ('variant-only', {'a' * 16 + '_bp.metallib': b'pulling', 'inputs.tsv': b'stamp'}, [img]),
        ):
            with self.subTest(case=label):
                pack_app.shader_lib.write(contents, str(img))
                self.assertEqual(pack_app.msl_inputs(str(lib)), want)
        self.assertFalse(pack_app.shader_lib.has_library(str(lib)))   # variant-only still differs from has_library (*_b.metallib)
        full = {f'{i:04x}_b.metallib': b'lib' for i in range(64)}
        full['inputs.tsv'] = b'stamp'
        pack_app.shader_lib.write(full, str(img))
        self.assertEqual(pack_app.msl_inputs(str(lib)), [img])
        self.assertTrue(pack_app.shader_lib.has_library(str(lib)))
        # Verify short-circuit: after the image index is cached, has_app_library decodes only the first matching entry.
        orig_name, seen_names = pack_app.rfs.Image.name, []
        with mock.patch.object(pack_app.rfs.Image, 'name', lambda image_self, k: (seen_names.append(k), orig_name(image_self, k))[1]):
            self.assertEqual(pack_app.msl_inputs(str(lib)), [img])
        self.assertEqual(len(seen_names), 1)
        # Repeat Mac pack reuses the packed image, and a real content change invalidates reuse.
        self.args.msl = str(lib)
        self.pack(); self.assert_reused()
        full['0000_b.metallib'] = b'changed library'
        pack_app.shader_lib.write(full, str(img))
        self.assert_repacked(); self.assert_reused()

    def test_source_identity_invalidates_reuse_and_matches_metadata(self):
        # Same selected runtime files, different checkout provenance: the cache
        # must not keep an earlier DMCommit, including clean/dirty/no-git changes.
        info = Path(self.args.out) / 'Contents/Info.plist'
        with mock.patch.object(pack_app, 'source_commit') as commit:
            for i, identity in enumerate(('a' * 12, 'b' * 12, 'b' * 12 + '+dirty', None)):
                with self.subTest(identity=identity):
                    commit.return_value = identity; commit.reset_mock()
                    self.assert_repacked(); commit.assert_called_once_with()
                    if i: self.assertEqual({Path(c[-1]).name for c in self.commands if '--sign' in c}, {'dmhost', Path(self.args.out).name + '.partial'})
                    self.assertEqual(plistlib.loads(info.read_bytes()).get('DMCommit'), identity)
                    commit.reset_mock(); self.assert_reused(); commit.assert_called_once_with()

    def test_each_selected_file_content_invalidates_even_with_same_stat(self):
        self.pack()
        names = ['dmhost', 'patched/main.patched.bin', 'patched/main.fixups.tsv', 'patched/main.gates.tsv', 'patched/main.cuts.tsv',
                 'patched/main.obs.tsv', 'patched/nro.tsv', 'msl/k.metallib', 'msl/k.json', 'msl/inputs.tsv', 'font/nintendo_ext.ttf',
                 'pso/gpu.mtl4a', 'pso/prebuilt.tsv', 'pso/rest_pairs.tsv', 'pso/archive.tsv', 'pso/gpu-prewarm-00.mtl4a', 'pso/gpu-prewarm-00.keys', 'pso/prewarm.tsv', 'env.txt', 'icon.jpg', 'source/launcher.c',
                 'tools/nso_syms.py', 'source/Launcher.swift', 'ios/Sources/LauncherSettings.swift', 'ios/Sources/LauncherRow.swift', 'ios/Sources/LauncherUsers.swift', 'ios/Sources/SaveSyncReport.swift',   # the settings window's sources
                 'host/save_sync.c', 'host/save_sync.h', 'host/save_sync_apple.m', 'host/hle_account_users.c', 'host/account_users.h',   # the cloud-save and local-account code the launcher links
                 'host/input_map.h', 'host/dm_input.h']   # the host's input-map parser shared with the launcher
        names += ['profile/' + n for n in pack_app.TABLES]
        for name in names:
            with self.subTest(name=name):
                p = self.tmp / name; st = p.stat(); data = p.read_bytes(); p.write_bytes(bytes([data[0] ^ 1]) + data[1:])
                os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns)); self.assert_repacked()

    def test_romfs_and_aoc_stat_trees_include_paths_modes_and_empty_directories(self):
        self.pack()
        for name in ('romfs/marker', 'aoc/1/data'):
            with self.subTest(name=name):
                p = self.tmp / name; p.write_bytes(b'changed size'); self.assert_repacked()
                p.chmod(0o600); self.assert_repacked()
                p.with_name('added').write_bytes(b'new'); self.assert_repacked()
                p.with_name('added').rename(p.with_name('renamed')); self.assert_repacked()
        (self.tmp / 'romfs/new-empty').mkdir(); self.assert_repacked()

    def test_image_is_copied_once_and_its_changes_invalidate_reuse(self):
        import romfs_image
        source = self.tmp / 'romfs'; image = self.tmp / 'RomFS.img'
        romfs_image.pack(source, image); self.args.romfs = str(image)
        self.pack(); self.assert_reused()
        game_res = Path(self.args.out) / 'Contents/PlugIns/GameData.bundle/Contents/Resources'
        self.assertEqual((game_res / 'romfs.img').read_bytes(), image.read_bytes())
        self.assertFalse((game_res / 'romfs').exists())
        self.assertFalse((Path(self.args.out) / 'Contents/Resources/romfs.img').exists())
        (source / 'marker').write_text('new bytes'); romfs_image.pack(source, image)
        self.assert_repacked()

    def test_all_metadata_sign_identity_and_selected_paths_invalidate(self):
        self.pack()
        for name, value in [('name', 'New Game'), ('version', '2.0'), ('bundle_id', 'org.test.new'), ('category', 'public.app-category.action-games'),
                            ('lang', 'ja'), ('title_id', '0100000000000000'), ('marker', 'empty'), ('msl_name', 'custom'), ('sign', 'Fixture identity')]:
            with self.subTest(option=name): setattr(self.args, name, value); self.assert_repacked()
        for name in ('host', 'patched', 'romfs', 'msl', 'tables', 'font', 'aoc', 'pso', 'env_file', 'icon', 'pso_pairs'):
            with self.subTest(path=name):
                old = Path(getattr(self.args, name)); new = old.with_name(old.name + '-other')
                if old.is_dir(): shutil.copytree(old, new)
                else: shutil.copy2(old, new)
                setattr(self.args, name, str(new)); self.assert_repacked()

    def test_compiler_sdk_and_resolved_sign_tool_invalidate(self):
        self.pack()
        self.clang_version = 'clang fixture 2'; self.assert_repacked()
        self.clang.write_text('changed compiler'); self.assert_repacked()
        self.swiftc_version = 'swiftc fixture 2'; self.assert_repacked()
        self.swiftc.write_text('changed Swift compiler'); self.assert_repacked()
        self.sdk_version = '28.0'; self.assert_repacked()
        self.sdk = self.tmp / 'other-sdk'; self.sdk.mkdir(); self.assert_repacked()
        self.codesign = self.tmp / 'bin/other-codesign'; self.assert_repacked()
        self.codesign.write_text('changed signing tool'); self.assert_repacked()

    def test_launcher_is_linked_from_its_c_and_swift_sources(self):
        self.pack()
        c = next(c for c in self.commands if Path(c[0]).name == 'clang' and '-o' in c)
        s = next(c for c in self.commands if Path(c[0]).name == 'swiftc' and '-o' in c)
        self.assertIn('-c', c); self.assertIn('-parse-as-library', s)
        self.assertEqual(s[s.index('-o') + 1], str(Path(self.args.out).resolve().with_name('Game.app.partial') / 'Contents/MacOS/nxnative'))
        self.assertIn(c[c.index('-o') + 1], s)   # launcher.c's object, with its main
        sync = next(c for c in self.commands if Path(c[0]).name == 'clang' and '-o' in c and c[-1].endswith('save_sync.c'))
        self.assertIn(sync[sync.index('-o') + 1], s)   # save_sync.c's object: the launcher sends the save once the host has exited
        sync_apple = next(c for c in self.commands if Path(c[0]).name == 'clang' and '-o' in c and c[-1].endswith('save_sync_apple.m'))
        self.assertIn('-fobjc-arc', sync_apple)
        self.assertIn(sync_apple[sync_apple.index('-o') + 1], s)   # save_sync_apple.m's object: NSFileCoordinator wrapper shared with host/iOS
        events = next(c for c in self.commands if Path(c[0]).name == 'clang' and '-o' in c and c[-1].endswith('session_events.c'))
        self.assertIn(events[events.index('-o') + 1], s)   # session_events.c's object: pre-spawn boot_failed events under DM_EVENTS
        self.assertEqual([Path(x).name for x in s if x.endswith('.swift')], [
            'Launcher.swift', 'LauncherSettings.swift', 'LauncherRow.swift', 'LauncherUsers.swift', 'SaveSyncReport.swift', 'PrewarmUpload.swift',
        ])

    def test_selected_file_modes_and_file_additions_and_removals_invalidate(self):
        self.pack()
        (self.tmp / 'dmhost').chmod(0o755); self.assert_repacked()
        for name in ('patched/new.patched.bin', 'patched/new.fixups.tsv', 'msl/new.metallib', 'font/new.ttf', 'pso/new.mtl4a'):
            (self.tmp / name).write_text('new')
        self.assert_repacked()
        dm = Path(self.args.out) / 'Contents/Resources/dm'
        self.assertEqual((dm / 'new.patched.bin').read_text(), 'new')
        (self.tmp / 'profile/c1_full.tsv').unlink(); self.assert_repacked()
        self.assertFalse((dm / 'c1_full.tsv').exists())
        (self.tmp / 'patched/new.patched.bin').unlink(); (self.tmp / 'patched/new.fixups.tsv').unlink(); self.assert_repacked()

    def test_finder_detritus_is_not_an_input_and_never_reaches_the_bundle(self):
        # An exFAT build folder (an external drive) keeps a file's extended attributes in a "._name" file beside it: taken as an input they would be packed as a module or a
        # shader, and left in the bundle they fail codesign ("code object is not signed at all", In subcomponent: Contents/MacOS/._nxnative).
        for name in ('patched/._main.patched.bin', 'msl/._k.metallib', 'font/._nintendo_ext.ttf', 'pso/._gpu.mtl4a', 'romfs/._marker'):
            (self.tmp / name).write_bytes(b'appledouble')
        (self.tmp / 'romfs/.DS_Store').write_bytes(b'finder')
        self.pack()
        out = Path(self.args.out)
        self.assertEqual(list(out.rglob('._*')), [])
        self.assertEqual(list(out.rglob('.DS_Store')), [])
        info = plistlib.loads((out / 'Contents/Info.plist').read_bytes())
        self.assertEqual(info['DMModuleFiles'], ['main.cuts.tsv', 'main.fixups.tsv', 'main.gates.tsv', 'main.obs.tsv', 'main.patched.bin', 'nro.tsv'])
        self.assertEqual(sorted(p.name for p in (out / 'Contents/Resources/dm/font').iterdir()), ['nintendo_ext.ttf'])
        self.assertEqual(sorted(p.name for p in (out / 'Contents/PlugIns/PipelineArchive.bundle/Contents/Resources/pso').iterdir()), ['archive.tsv', 'gpu-prewarm-00.keys', 'gpu-prewarm-00.mtl4a', 'gpu.mtl4a', 'prebuilt.tsv', 'prewarm.tsv', 'rest_pairs.tsv'])
        self.assert_reused()

    def test_output_path_and_optional_inputs_invalidate(self):
        self.pack()
        old = Path(self.args.out); new = old.with_name('Other.app')
        shutil.copytree(old, new); shutil.copy2(self.key, Path(str(new) + '.key'))
        self.args.out = str(new); self.assert_repacked()
        for name in ('icon', 'env_file', 'aoc', 'pso', 'pso_pairs'):
            with self.subTest(option=name): setattr(self.args, name, None); self.assert_repacked()

    def test_packer_source_content_invalidates(self):
        source = self.tmp / 'source/pack_app.py'; shutil.copy2(pack_app.__file__, source)
        with mock.patch.object(pack_app, '__file__', str(source)):
            self.pack(); source.write_text(source.read_text() + '\n# fixture change\n'); self.assert_repacked()

    def test_output_missing_modified_mode_time_path_and_directory_invalidate(self):
        self.pack()
        launcher = Path(self.args.out) / 'Contents/MacOS/nxnative'
        launcher.chmod(0o644); self.assert_repacked()
        launcher.unlink(); self.assert_repacked()
        launcher.write_bytes(b'broken'); self.assert_repacked()
        st = launcher.stat(); os.utime(launcher, ns=(st.st_atime_ns, st.st_mtime_ns + 1000000000)); self.assert_repacked()
        extra = Path(self.args.out) / 'Contents/extra'; extra.mkdir(); self.assert_repacked()
        empty = Path(self.args.out) / 'Contents/PlugIns/GameData.bundle/Contents/Resources/romfs/empty'
        empty.chmod(0o700); self.assert_repacked()
        empty.rename(empty.with_name('renamed')); self.assert_repacked()
        shutil.rmtree(self.args.out); self.assert_repacked()

    def test_data_bundles_reused_only_as_the_last_pack_left_them(self):
        # a pack that changes the host clones the data bundles with their signatures; one whose files changed since the last pack (its seal in the app is its code hash only) is made again
        def signed(): return {Path(c[-1]).name for c in self.commands if '--sign' in c}   # what the last pack signed
        self.pack()
        app, plugins = Path(self.args.out), Path(self.args.out) / 'Contents/PlugIns'
        bundles = {'GameData.bundle', 'ShaderLibraries.bundle', 'PipelineArchive.bundle', 'AddOnContent.bundle'}
        self.assertEqual({p.name for p in plugins.iterdir()}, bundles)
        (self.tmp / 'dmhost').write_bytes(b'other host')
        out = self.pack()
        for label in ('game files', 'shader libraries', 'pipeline archive', 'add-on content'): self.assertIn(f'step: {label} (reused, signed)\n', out)
        self.assertEqual(signed(), {'dmhost', app.name + '.partial'})
        changes = (('GameData.bundle/Contents/Resources/romfs/marker', lambda p: p.write_bytes(b'gamf')),   # the same size
                   ('ShaderLibraries.bundle/Contents/Resources/msl/msl/added.metallib', lambda p: p.write_bytes(b'x')),
                   ('PipelineArchive.bundle/Contents/Resources/pso/gpu.mtl4a', Path.unlink),
                   ('AddOnContent.bundle/Contents/Resources/aoc/1/data', lambda p: p.chmod(0o600)))
        for name, change in changes:
            with self.subTest(change=name):
                change(plugins / name); out = self.pack()
                self.assertEqual(len([n for n in signed() if n.endswith('.bundle')]), 1)   # that bundle only
                self.assertEqual(out.count('(reused, signed)'), 3)
        self.assertEqual((plugins / 'GameData.bundle/Contents/Resources/romfs/marker').read_bytes(), b'game')
        self.assertFalse((plugins / 'ShaderLibraries.bundle/Contents/Resources/msl/msl/added.metallib').exists())
        self.assertTrue((plugins / 'PipelineArchive.bundle/Contents/Resources/pso/gpu.mtl4a').is_file())
        self.key.unlink(); self.args.name = 'Renamed'   # no record of what the last pack left: nothing is reused
        self.pack(); self.assertEqual(signed() & bundles, bundles)

    def test_a_change_time_that_moved_alone_reuses_what_has_the_packed_bytes(self):
        # macOS moves the change time of a cloned bundle's files after the pack that cloned them, so the next pack never found them as recorded and signed the game again (Ocarina of
        # Time, 36 GB: every second pack). Such a file is read and compared with the digest the key holds: the same bytes are reused, other bytes behind the same size and time are not
        def signed(): return {Path(c[-1]).name for c in self.commands if '--sign' in c}
        def moved(paths):   # their change times alone
            for p in paths:
                before = p.stat(); time.sleep(0.01); p.chmod(before.st_mode & 0o7777); after = p.stat()
                self.assertNotEqual(before.st_ctime_ns, after.st_ctime_ns)
                self.assertEqual((before.st_mode, before.st_size, before.st_mtime_ns), (after.st_mode, after.st_size, after.st_mtime_ns))
        def same_stat(p, data):   # other bytes, the size and the modification time kept
            st = p.stat(); p.write_bytes(data); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.pack()
        app = Path(self.args.out); plugins = app / 'Contents/PlugIns'
        marker = plugins / 'GameData.bundle/Contents/Resources/romfs/marker'
        archive = plugins / 'PipelineArchive.bundle/Contents/Resources/pso/gpu.mtl4a'
        files = lambda: [p for p in plugins.rglob('*') if p.is_file()]
        self.assertEqual(json.loads(self.key.read_text())['seals']['Contents/PlugIns/GameData.bundle/Contents/Resources/romfs/marker'], hashlib.sha256(b'game').hexdigest())
        moved(files()); self.assert_reused()   # the app as it is
        self.assertEqual(json.loads(self.key.read_text())['app'], pack_app.inventory(app))   # and its times recorded anew: the next pack reads none of it
        real, read = pack_app.digest, []
        with mock.patch.object(pack_app, 'digest', lambda p: (read.append(Path(p)), real(p))[1]): self.assert_reused()
        self.assertFalse([p for p in read if app in p.parents])
        moved(files()); (self.tmp / 'dmhost').write_bytes(b'other host'); out = self.pack()   # the bundles, in a pack that changes the host
        self.assertEqual(out.count('(reused, signed)'), 4); self.assertEqual(signed(), {'dmhost', app.name + '.partial'})
        same_stat(marker, b'gamf'); (self.tmp / 'dmhost').write_bytes(b'third host'); out = self.pack()
        self.assertEqual(out.count('(reused, signed)'), 3); self.assertIn('GameData.bundle', signed())
        self.assertEqual(marker.read_bytes(), b'game')
        same_stat(archive, b'archivf'); self.assert_repacked()   # with unchanged inputs too
        self.assertEqual(archive.read_bytes(), b'archive')
        moved([plugins / 'GameData.bundle']); self.assert_repacked()   # a folder has no bytes to compare
        with mock.patch.object(pack_app, 'SEAL_READ', 2):   # a large file takes its digest from its bundle's signature: one that has none there is reused only with its times as recorded
            self.args.name = 'Large'; self.pack()
            self.assertNotIn('Contents/PlugIns/GameData.bundle/Contents/Resources/romfs/marker', json.loads(self.key.read_text())['seals'])
            moved([marker]); (self.tmp / 'dmhost').write_bytes(b'fourth host'); out = self.pack()
            self.assertEqual(out.count('(reused, signed)'), 3); self.assertIn('GameData.bundle', signed())
        key = json.loads(self.key.read_text()); del key['seals']; self.key.write_text(json.dumps(key))   # a key from before the digests
        moved(files()); self.assert_repacked()
        self.assertEqual(signed() & {'GameData.bundle', 'ShaderLibraries.bundle', 'PipelineArchive.bundle', 'AddOnContent.bundle'}, {'GameData.bundle', 'ShaderLibraries.bundle', 'PipelineArchive.bundle', 'AddOnContent.bundle'})

    def test_a_large_input_whose_change_time_alone_moved_is_read_and_taken_as_packed(self):
        # the system moves the change times of the build folder's large files as well (Ocarina of Time's library image, minutes after its build): the RomFS image, the library image
        # and the pipeline archive's files are keyed by their times, so each is read once and compared with the SHA-256 the last pack recorded; other bytes pack its bundle again
        import romfs_image
        image = self.tmp / 'RomFS.img'; romfs_image.pack(self.tmp / 'romfs', image); self.args.romfs = str(image)
        lib = self.tmp / 'cache/b-0123456789ab'; lib.mkdir(parents=True)
        for n, b in (('k_b.metallib', b'library'), ('k_b.json', b'{}'), ('k_b.metal', b'source'), ('inputs.tsv', b'stamp')): (lib / n).write_bytes(b)
        self.assertTrue(pack_app.shader_lib.pack(str(lib), say=lambda m: None)); self.args.msl = str(lib); library = self.tmp / 'cache/b-0123456789ab.img'
        archive = self.tmp / 'pso/gpu.mtl4a'
        def signed(): return {Path(c[-1]).name for c in self.commands if '--sign' in c}
        def moved(*paths):
            for p in paths: before = p.stat().st_ctime_ns; time.sleep(0.01); p.chmod(p.stat().st_mode & 0o7777); self.assertNotEqual(p.stat().st_ctime_ns, before)
        def reads():   # a reuse → the inputs it read whole
            real, read = pack_app.digest, []
            with mock.patch.object(pack_app, 'digest', lambda p: (read.append(Path(p)), real(p))[1]): self.assert_reused()
            return {p for p in read if p in (image, library, archive)}
        self.pack()
        sources = json.loads(self.key.read_text())['sources']
        self.assertEqual({k: v['sha256'] for k, v in sources.items() if Path(k) in (image, library, archive)}, {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (image, library, archive)})
        self.assertEqual(reads(), set())
        for p in (image, library, archive):
            with self.subTest(input=p.name):
                moved(p); self.assertEqual(reads(), {p}); self.assertEqual(reads(), set())   # read once; the time it has now is in the record
        moved(image, library, archive); (self.tmp / 'dmhost').write_bytes(b'other host'); out = self.pack()   # and in a pack that changes the host: every bundle cloned
        self.assertEqual(out.count('(reused, signed)'), 4); self.assertEqual(signed(), {'dmhost', Path(self.args.out).name + '.partial'})
        self.assertEqual(reads(), set())
        st = archive.stat(); archive.write_bytes(b'archivf'); os.utime(archive, ns=(st.st_atime_ns, st.st_mtime_ns))   # other bytes behind the same size and time
        out = self.pack(); self.assertEqual(out.count('(reused, signed)'), 3); self.assertIn('PipelineArchive.bundle', signed())
        self.assertEqual((Path(self.args.out) / 'Contents/PlugIns/PipelineArchive.bundle/Contents/Resources/pso/gpu.mtl4a').read_bytes(), b'archivf')
        key = json.loads(self.key.read_text()); del key['sources']; self.key.write_text(json.dumps(key))   # no digests in the record: an input is as packed only with its times as recorded,
        out = self.pack(); self.assertEqual(out.count('(reused, signed)'), 2)   # which the two images, whose change times moved above, no longer have
        self.assertEqual(signed() & {'GameData.bundle', 'ShaderLibraries.bundle', 'PipelineArchive.bundle'}, {'GameData.bundle', 'ShaderLibraries.bundle'})

    def test_microphone_metadata_matches_the_supported_import(self):
        module = self.tmp / 'patched/main.patched.bin'
        cases = (
            ('_ZN2nn5audio12ListAudioInsEPNS0_11AudioInInfoEi', False, False),
            (pack_app.nso_syms._INPUT_STREAM_OPEN, True, False),
            (pack_app.nso_syms._INPUT_STREAM_OPEN, False, True),
            (pack_app.nso_syms._INPUT_STREAM_OPEN_EVENT, True, False),
            (pack_app.nso_syms._INPUT_STREAM_OPEN_EVENT, False, True),
            ('_ZN2nn5audio11OpenAudioInEPNS0_7AudioInEPNS_2os11SystemEventEPKcRKNS0_16AudioInParameterE', True, False),
            ('_ZN2nn5audio11OpenAudioInEPNS0_7AudioInEPNS_2os11SystemEventEPKcRKNS0_16AudioInParameterE', False, True),
            ('_ZN2nn5audio11OpenAudioInEPNS0_7AudioInEPKcRKNS0_16AudioInParameterE', False, True),
            ('_ZN2nn5audio18OpenDefaultAudioInEPNS0_7AudioInEPNS_2os11SystemEventERKNS0_16AudioInParameterE', False, True),
            ('_ZN2nn5audio18OpenDefaultAudioInEPNS0_7AudioInERKNS0_16AudioInParameterE', False, True),
        )
        for name, defined, supported in cases:
            with self.subTest(name=name, defined=defined):
                module.write_bytes(module_with_import(name, defined))
                self.pack()
                info = plistlib.loads((Path(self.args.out) / 'Contents/Info.plist').read_bytes())
                self.assertEqual('NSMicrophoneUsageDescription' in info, supported)

    def test_arm32_modules_packed_reused_and_validated(self):
        patched = self.tmp / 'patched'
        shutil.rmtree(patched); patched.mkdir()
        for mod in ('main', 'sdk'):
            (patched / f'{mod}.bin').write_bytes(f'{mod}-img'.encode())
            (patched / f'{mod}.tr.bin').write_bytes(f'{mod}-tr'.encode())
            (patched / f'{mod}.tr.idx').write_bytes(f'{mod}-idx'.encode())
            (patched / f'{mod}.fixups.tsv').write_bytes(b'# ARCH\t32\n# TEXT_END\t1000\n')
        for junk in ('._main.bin', '._main.tr.bin', '._main.tr.idx', '._main.fixups.tsv'):
            (patched / junk).write_bytes(b'appledouble')
        self.pack()
        out = Path(self.args.out)
        want = ['main.bin', 'main.fixups.tsv', 'main.tr.bin', 'main.tr.idx', 'sdk.bin', 'sdk.fixups.tsv', 'sdk.tr.bin', 'sdk.tr.idx']
        info = plistlib.loads((out / 'Contents/Info.plist').read_bytes())
        self.assertEqual(info['DMModuleFiles'], want)
        dm = out / 'Contents/Resources/dm'
        for name in want:
            self.assertEqual((dm / name).read_bytes(), (patched / name).read_bytes())
        self.assertEqual(list(out.rglob('._*')), [])
        self.assert_reused()
        for ext in pack_app.ARM32_MODULE_EXTS:
            with self.subTest(mutated=f'main.{ext}'):
                p = patched / f'main.{ext}'; st = p.stat(); data = p.read_bytes()
                p.write_bytes(bytes([data[0] ^ 1]) + data[1:])
                os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
                self.assert_repacked()
        # ELF32 guest image audio input import sets NSMicrophoneUsageDescription; .tr.bin is ignored.
        sym = '_ZN2nn5audio11OpenAudioInEPNS0_7AudioInEPKcRKNS0_16AudioInParameterE'.encode()
        strtab = b'\0' + sym + b'\0'
        elf32 = bytearray(0x100)
        struct.pack_into('<I', elf32, 4, 0x10)
        elf32[0x10:0x14] = b'MOD0'
        struct.pack_into('<i', elf32, 0x14, 0x30)
        for idx, (t, v) in enumerate([(6, 0x80), (5, 0xc0), (11, 16), (0, 0)]):
            struct.pack_into('<iI', elf32, 0x40 + idx * 8, t, v)
        struct.pack_into('<IIIBBH', elf32, 0x80 + 16, 1, 0, 0, 1 << 4, 0, 0)
        elf32[0xc0:0xc0 + len(strtab)] = strtab
        (patched / 'main.tr.bin').write_bytes(bytes(elf32))
        self.pack()
        self.assertNotIn('NSMicrophoneUsageDescription', plistlib.loads((out / 'Contents/Info.plist').read_bytes()))
        (patched / 'main.bin').write_bytes(bytes(elf32))
        self.pack()
        self.assertIn('NSMicrophoneUsageDescription', plistlib.loads((out / 'Contents/Info.plist').read_bytes()))
        for ext in pack_app.ARM32_MODULE_EXTS:
            with self.subTest(missing=f'sdk.{ext}'):
                p = patched / f'sdk.{ext}'; saved = p.read_bytes(); p.unlink()
                try:
                    with self.assertRaisesRegex(SystemExit, rf'incomplete translated module sdk.*sdk\.{re.escape(ext)}'):
                        self.pack()
                finally:
                    p.write_bytes(saved)
        # Orphan ARM32 fixups table without its binary/translation outputs is rejected.
        saved_sdk = {ext: (patched / f'sdk.{ext}').read_bytes() for ext in ('bin', 'tr.bin', 'tr.idx')}
        for ext in saved_sdk: (patched / f'sdk.{ext}').unlink()
        try:
            with self.assertRaisesRegex(SystemExit, r'incomplete translated module sdk.*sdk\.bin.*sdk\.tr\.bin.*sdk\.tr\.idx'):
                self.pack()
        finally:
            for ext, data in saved_sdk.items(): (patched / f'sdk.{ext}').write_bytes(data)
        # Mixed ARM64 and ARM32 modules in one patched directory are rejected.
        (patched / 'extra.patched.bin').write_bytes(b'a64'); (patched / 'extra.fixups.tsv').write_bytes(b'fix')
        with self.assertRaisesRegex(SystemExit, 'mixed ARM64 and ARM32 modules'):
            self.pack()

    def test_a_pack_that_stops_leaves_the_bundles_of_the_app_in_place_reusable(self):
        # the usual moment a pack is stopped is while it signs: the app is the old one, and its record went with the attempt, so the next pack signed every bundle again (Ocarina of
        # Time: 36 GB). The record is set aside instead, for the bundles alone
        def signed(): return {Path(c[-1]).name for c in self.commands if '--sign' in c}
        self.pack(); app = Path(self.args.out); aside = Path(self.args.out + '.key.replaced')
        host = (app / 'Contents/MacOS/dmhost').read_bytes()
        (self.tmp / 'dmhost').write_bytes(b'other host'); self.failed_tool = 'codesign'
        with self.assertRaisesRegex(SystemExit, 'fixture codesign failed'): self.pack()
        self.assertFalse(self.key.exists()); self.assertTrue(aside.is_file())
        self.assertEqual((app / 'Contents/MacOS/dmhost').read_bytes(), host)   # the app in place is the old one
        with self.assertRaisesRegex(SystemExit, 'fixture codesign failed'): self.pack()   # and again: the record stays aside
        self.assertFalse(self.key.exists()); self.assertTrue(aside.is_file())
        (self.tmp / 'dmhost').write_bytes(b'host'); self.failed_tool = None   # the inputs of the pack that finished: still a pack, never "reused" from a record set aside
        out = self.pack()
        self.assertNotIn('reused (inputs unchanged)', out); self.assertEqual(out.count('(reused, signed)'), 4)
        self.assertEqual(signed(), {'dmhost', app.name + '.partial'})
        self.assertTrue(self.key.is_file()); self.assertFalse(aside.exists())
        self.assert_reused()
        self.failed_tool = 'codesign'; self.args.name = 'Renamed'   # a bundle changed in the app since: made again, as from the key
        with self.assertRaises(SystemExit): self.pack()
        (app / 'Contents/PlugIns/GameData.bundle/Contents/Resources/romfs/marker').write_bytes(b'gamf'); self.failed_tool = None
        out = self.pack(); self.assertEqual(out.count('(reused, signed)'), 3); self.assertIn('GameData.bundle', signed())

    def test_large_files_are_not_read_for_the_keys(self):
        # the shader libraries and the pipeline archive are keyed by stat, as the RomFS: a pack that changes only the host reads none of the game's data
        self.pack(); (self.tmp / 'dmhost').write_bytes(b'other host')
        real, read = pack_app.digest, []
        with mock.patch.object(pack_app, 'digest', lambda p: (read.append(Path(p)), real(p))[1]): self.pack()
        self.assertIn(self.tmp / 'dmhost', read)
        self.assertFalse([p for p in read if p.parent in (self.tmp / 'msl', self.tmp / 'pso')])

    def test_programs_in_data_bundles(self):
        # a game of several programs: each other program's RomFS in a data bundle of its own, its libraries with the first's in ShaderLibraries, reused as the first program's
        t = self.tmp
        for d in ('p1/patched', 'p1/romfs', 'p1/msl', 'p1/profile', 'p1/html'): (t / d).mkdir(parents=True)
        for n, b in (('patched/main.patched.bin', b'code1'), ('patched/main.fixups.tsv', b'f1'), ('romfs/data', b'game1'), ('msl/k.metallib', b'lib1'), ('profile/shader_map.tsv', b'map1'), ('html/index.html', b'page')):
            (t / 'p1' / n).write_bytes(b)
        self.args.program = ['\t'.join(['1', *(str(t / 'p1' / d) for d in ('patched', 'romfs', 'msl', 'profile', 'html'))])]
        self.pack()
        res, plugins = Path(self.args.out) / 'Contents/Resources', Path(self.args.out) / 'Contents/PlugIns'
        self.assertFalse((res / 'p1/romfs').exists() or (res / 'p1/romfs').is_symlink())
        self.assertEqual((plugins / 'GameData1.bundle/Contents/Resources/p1/romfs/data').read_bytes(), b'game1')
        self.assertEqual((res / 'p1/html/index.html').read_bytes(), b'page')
        self.assertEqual((plugins / 'ShaderLibraries.bundle/Contents/Resources/msl/p1/msl/k.metallib').read_bytes(), b'lib1')
        programs_tsv = (res / 'dm/programs.tsv').read_text()
        self.assertIn('DM_ROMFS=@C@/PlugIns/GameData.bundle/Contents/Resources/romfs\tDM_MSL_DIR=@C@/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl', programs_tsv)
        self.assertIn('DM_PSO_BUNDLE=@C@/PlugIns/PipelineArchive.bundle/Contents/Resources/pso', programs_tsv)
        self.assertIn('DM_ROMFS=@C@/PlugIns/GameData1.bundle/Contents/Resources/p1/romfs\tDM_MSL_DIR=@C@/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl/p1', programs_tsv)
        self.assertIn('DM_HTML=@R@/p1/html', programs_tsv)
        (t / 'dmhost').write_bytes(b'other host')
        self.assertEqual(self.pack().count('(reused, signed)'), 5)
        (t / 'p1/romfs/data').write_bytes(b'game2')
        out = self.pack()
        self.assertIn('step: program 1 game files\n', out); self.assertEqual(out.count('(reused, signed)'), 4)
        self.assertEqual((plugins / 'GameData1.bundle/Contents/Resources/p1/romfs/data').read_bytes(), b'game2')
        (t / 'p1/msl/k.metallib').write_bytes(b'lib2')
        self.assertIn('step: shader libraries\n', self.pack())

    def test_shaderless_entry_packs_the_rendering_programs_library(self):
        t = self.tmp
        self.args.msl = ''
        self.args.pso = None
        self.args.program = ['\t'.join(['1', *(str(t / d) for d in ('patched', 'romfs', 'msl', 'profile', 'html'))])]
        self.pack()
        res, plugins = Path(self.args.out) / 'Contents/Resources', Path(self.args.out) / 'Contents/PlugIns'
        msl_dir = plugins / 'ShaderLibraries.bundle/Contents/Resources/msl'
        self.assertEqual(list(msl_dir.iterdir()), [msl_dir / 'p1'])
        self.assertEqual((msl_dir / 'p1/msl/k.metallib').read_bytes(), b'lib')
        self.assertIn('DM_MSL_DIR=@C@/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl/p1', (res / 'dm/programs.tsv').read_text())

    def test_program_shader_bundle_reuses_canonical_image_name(self):
        library = self.tmp / 'b-abcdef012345'
        shutil.copytree(self.tmp / 'msl', library)
        self.assertTrue(pack_app.shader_lib.pack(library, say=lambda s: None))
        program = ['1', *(str(self.tmp / p) for p in ('patched', 'romfs')), f'{library}.img', str(self.tmp / 'profile'), str(self.tmp / 'html')]
        self.args.program = ['\t'.join(program)]
        self.pack()
        packed = Path(self.args.out) / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl/p1'
        self.assertEqual([p.name for p in packed.iterdir()], ['b-abcdef012345.img'])

        program[3] = str(library)
        self.args.program = ['\t'.join(program)]
        self.assertIn('step: shader libraries (reused, signed)\n', self.pack())
        self.assertEqual([p.name for p in packed.iterdir()], ['b-abcdef012345.img'])

    def test_other_programs_romfs_beside_the_romfs(self):   # a NUP of several programs (scripts/pack_nup.py): romfs_programs/ beside the RomFS, in a data bundle of its own, where the host looks
        t = self.tmp; (t / 'romfs_programs').mkdir(); (t / 'romfs_programs/0.img').write_bytes(b'switch 1 data')
        self.pack()
        res, plugins = Path(self.args.out) / 'Contents/Resources', Path(self.args.out) / 'Contents/PlugIns'
        self.assertFalse((res / 'romfs_programs').exists() or (res / 'romfs_programs').is_symlink())
        self.assertEqual((plugins / 'GameDataPrograms.bundle/Contents/Resources/romfs_programs/0.img').read_bytes(), b'switch 1 data')
        self.assert_reused()
        (t / 'romfs_programs/0.img').write_bytes(b'switch 1 data, updated')
        self.assertIn("step: other programs' game files\n", self.pack())
        self.assertEqual((plugins / 'GameDataPrograms.bundle/Contents/Resources/romfs_programs/0.img').read_bytes(), b'switch 1 data, updated')
        shutil.rmtree(t / 'romfs_programs'); self.pack()
        self.assertFalse((res / 'romfs_programs').exists() or (plugins / 'GameDataPrograms.bundle').exists())

    def test_unpacked_files_and_unselected_split_pairs_do_not_invalidate(self):
        self.pack()
        for name in ('msl/k.metal', 'msl/_b_build.json', 'msl/analysis/report.txt', 'patched/main.sites.tsv', 'profile/game.tsv',
                     'font/readme.txt', 'pso/analysis.txt', 'split.tsv'):
            p = self.tmp / name; p.parent.mkdir(exist_ok=True); p.write_text('not packed'); self.assert_reused()
        (self.tmp / 'split.tsv').unlink(); self.assert_reused()

    def test_split_pairs_fallback_is_selected_only_without_profile_pairs(self):
        (self.tmp / 'profile/pso_pairs.tsv').unlink(); self.pack()
        target = Path(self.args.out) / 'Contents/Resources/dm/pso_pairs.tsv'
        self.assertEqual(target.read_bytes(), b'split')
        (self.tmp / 'split.tsv').write_bytes(b'new split'); self.assert_repacked()
        self.assertEqual(target.read_bytes(), b'new split')

    def test_missing_selected_inputs_fail_before_reuse_or_partial_creation(self):
        self.pack()
        for name in ('dmhost', 'patched/main.fixups.tsv', 'msl/k.metallib', 'romfs/marker', 'pso/prebuilt.tsv', 'env.txt', 'icon.jpg',
                     'font', 'aoc', 'profile', 'bin/clang', 'bin/swiftc', 'sdk', 'bin/codesign', 'source/launcher.c', 'source/Launcher.swift', 'ios/Sources/LauncherRow.swift', 'ios/Sources/SaveSyncReport.swift'):
            with self.subTest(name=name):
                p = self.tmp / name; hidden = p.with_name(p.name + '.hidden'); p.rename(hidden)
                try:
                    with self.assertRaises((SystemExit, OSError)): self.pack()
                    self.assertFalse(self.key.exists())
                    self.assertFalse(Path(self.args.out + '.partial').exists())
                finally: hidden.rename(p)
                self.pack()

    def test_failed_repack_drops_key_and_keeps_old_app(self):
        self.pack()
        before = (Path(self.args.out) / 'Contents/Info.plist').read_bytes()
        for tool in ('clang', 'swiftc', 'codesign'):
            with self.subTest(tool=tool):
                self.args.name += ' changed'; self.failed_tool = tool
                with self.assertRaisesRegex(SystemExit, 'fixture'): self.pack()
                self.assertFalse(self.key.exists())
                self.assertEqual((Path(self.args.out) / 'Contents/Info.plist').read_bytes(), before)
                self.failed_tool = None
        self.assert_repacked()

    def test_failed_icon_stops_before_build_and_copies(self):
        self.failed_tool = 'sips'
        with self.assertRaisesRegex(SystemExit, 'fixture sips failed'): self.pack()
        self.assertFalse(any('-o' in c or '--sign' in c or c[0] == '/bin/cp' for c in self.commands))

    def test_host_update_keeps_installed_app_and_data_bundle_inodes(self):
        def signed(app, *_):
            path = app / 'Contents/_CodeSignature/CodeResources'
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(plistlib.dumps({'files2': {'PlugIns/GameData.bundle': {'cdhash': b'same-data'}}}))
        def copied(srcs, dst, _):
            dst = Path(dst)
            for src in srcs:
                src = Path(src)
                target = dst / src.name if dst.is_dir() else dst
                if src.is_dir(): shutil.copytree(src, target, symlinks=True)
                elif src.is_symlink(): target.symlink_to(os.readlink(src))
                else: shutil.copy2(src, target)
        with mock.patch.object(pack_app, 'sign', signed), mock.patch.object(pack_app, 'copy', copied):
            self.pack()
            app = Path(self.args.out)
            game = app / 'Contents/PlugIns/GameData.bundle/Contents/Resources/romfs/marker'
            before = app.stat().st_ino, game.stat().st_ino
            (self.tmp / 'dmhost').write_bytes(b'new host')
            self.pack()
            self.assertEqual((app.stat().st_ino, game.stat().st_ino), before)
            self.assertEqual((app / 'Contents/MacOS/dmhost').read_bytes(), b'new host')
            self.assertTrue(any('--verify' in c and '--strict' in c for c in self.commands))
            self.assert_reused()
            (self.tmp / 'dmhost').write_bytes(b'third host')
            with mock.patch.object(pack_app, 'write_key', side_effect=OSError('key failed')):
                with self.assertRaisesRegex(OSError, 'key failed'): self.pack()
            self.assertEqual((app.stat().st_ino, game.stat().st_ino), before)
            self.assertEqual((app / 'Contents/MacOS/dmhost').read_bytes(), b'new host')
            self.assertFalse(self.key.exists())
            self.pack()
            self.assertEqual((app.stat().st_ino, game.stat().st_ino), before)
            self.assertEqual((app / 'Contents/MacOS/dmhost').read_bytes(), b'third host')

    def test_failed_atomic_replacement_drops_key_and_keeps_old_app(self):
        self.pack(); before = (Path(self.args.out) / 'Contents/Info.plist').read_bytes()
        self.args.name = 'changed'
        library = types.SimpleNamespace(renamex_np=mock.Mock(return_value=-1))
        with mock.patch.object(pack_app.ctypes, 'CDLL', return_value=library), mock.patch.object(pack_app.ctypes, 'get_errno', return_value=5):
            with self.assertRaises(OSError): self.pack()
        self.assertFalse(self.key.exists())
        self.assertEqual((Path(self.args.out) / 'Contents/Info.plist').read_bytes(), before)
        self.assert_repacked()

    def test_volume_without_atomic_swap_replaces_by_moves(self):   # Mac OS Extended (Journaled): renamex_np fails with [Errno 45] on the second build into the same folder
        self.pack(); before = (Path(self.args.out) / 'Contents/Info.plist').read_bytes()
        self.args.name = 'changed'
        library = types.SimpleNamespace(renamex_np=mock.Mock(return_value=-1))
        with mock.patch.object(pack_app.ctypes, 'CDLL', return_value=library), mock.patch.object(pack_app.ctypes, 'get_errno', return_value=errno.ENOTSUP):
            self.pack()
        library.renamex_np.assert_called()
        self.assertNotEqual((Path(self.args.out) / 'Contents/Info.plist').read_bytes(), before)
        self.assertTrue(self.key.exists())
        self.assertFalse(Path(self.args.out + '.old').exists())   # nothing left of the old app beside the new one
        self.assertIn('reused (inputs unchanged)', self.pack())   # the key matches the app that is in place

    def test_fallback_restores_the_old_app_when_a_move_fails(self):
        out, tmp = self.tmp / 'Game.app', self.tmp / 'Game.app.partial'
        for n, tree in ((out, 'old'), (tmp, 'new')): (n / 'Contents').mkdir(parents=True); (n / 'Contents/id').write_text(tree)
        real = Path.rename
        for failing in (tmp, Path(f'{out}.old')):   # the new app cannot move in, then the old one cannot move to tmp's place
            with self.subTest(failing=failing.name):
                def rename(path, target, failing=failing):
                    if path == failing and (failing == tmp or target == tmp): raise OSError(errno.EIO, 'fixture')
                    return real(path, target)
                with mock.patch.object(Path, 'rename', rename), self.assertRaises(OSError): pack_app.swap_by_moves(tmp, out)
                self.assertEqual((out / 'Contents/id').read_text(), 'old')
                self.assertEqual((tmp / 'Contents/id').read_text(), 'new')
        pack_app.swap_by_moves(tmp, out)
        self.assertEqual((out / 'Contents/id').read_text(), 'new')
        self.assertEqual((tmp / 'Contents/id').read_text(), 'old')

    def test_fallback_clears_an_old_app_a_killed_build_left_aside(self):
        out, tmp, aside = self.tmp / 'Game.app', self.tmp / 'Game.app.partial', self.tmp / 'Game.app.old'
        for n, tree in ((out, 'old'), (tmp, 'new'), (aside, 'killed')): (n / 'Contents').mkdir(parents=True); (n / 'Contents/id').write_text(tree)
        pack_app.swap_by_moves(tmp, out)
        self.assertEqual((out / 'Contents/id').read_text(), 'new')
        self.assertEqual((tmp / 'Contents/id').read_text(), 'old')
        self.assertFalse(aside.exists())

    def test_failed_key_write_rolls_back_app_and_drops_key(self):
        self.pack(); before = (Path(self.args.out) / 'Contents/Info.plist').read_bytes()
        self.args.name = 'changed'
        real_replace = Path.replace
        def fail_key(path, target):
            if str(target).endswith('.app.key'): raise OSError('fixture key write failed')
            return real_replace(path, target)
        with mock.patch.object(Path, 'replace', fail_key):
            with self.assertRaisesRegex(OSError, 'fixture key write'): self.pack()
        self.assertFalse(self.key.exists())
        self.assertFalse(Path(str(self.key) + '.partial').exists())
        self.assertEqual((Path(self.args.out) / 'Contents/Info.plist').read_bytes(), before)
        self.assert_repacked()


class Sign(unittest.TestCase):
    def setUp(self):
        self.app = Path(tempfile.mkdtemp(dir=TEST_ROOT)).resolve() / 'Game.app'; self.addCleanup(shutil.rmtree, self.app.parent)
        (self.app / 'Contents/MacOS').mkdir(parents=True)
        self.bundles = [self.app / 'Contents/PlugIns' / f'{n}.bundle' for n in ('GameData', 'ShaderLibraries')]
        for b in self.bundles: b.mkdir(parents=True)

    def test_new_bundles_are_signed_at_once_and_one_codesign_refuses_again_alone(self):
        # codesign reads a bundle on one core: the new data bundles' runs overlap (Ocarina of Time's shader libraries and pipeline archive: 70 s one after the other, 38 s together);
        # one refused for a copied file's Finder information is signed again after the others, then the host and the app, in that order
        calls, lock, together = [], threading.Lock(), threading.Barrier(2, timeout=20)
        def run(cmd):
            target = Path(str(cmd[-1])).name
            if str(cmd[0]) != 'codesign': return ''
            with lock: calls.append(target); n = calls.count(target)
            if target.endswith('.bundle') and n == 1:
                together.wait()   # times out, and fails the test, unless both runs are under way
                if target == 'ShaderLibraries.bundle': raise SystemExit('codesign failed (1): resource fork, Finder information, or similar detritus not allowed')
            return ''
        with mock.patch.object(pack_app, 'run', run), mock.patch.object(pack_app.subprocess, 'run') as cleared:
            pack_app.sign(self.app, '-', 'codesign', self.bundles)
        self.assertEqual(sorted(calls[:2]), ['GameData.bundle', 'ShaderLibraries.bundle'])
        self.assertEqual(calls[2:], ['ShaderLibraries.bundle', 'dmhost', 'Game.app'])
        self.assertEqual([c.args[0][:2] for c in cleared.call_args_list], [['xattr', '-cr']])   # the attributes cleared once, for the one refused

    def test_another_failure_stops_the_pack(self):
        def run(cmd):
            if Path(str(cmd[-1])).name == 'GameData.bundle': raise SystemExit('codesign failed (1): no identity found')
            return ''
        with mock.patch.object(pack_app, 'run', run), self.assertRaisesRegex(SystemExit, 'no identity found'): pack_app.sign(self.app, 'X', 'codesign', self.bundles)

    def test_no_new_bundle(self):   # a pack that reused them all: the host, then the app
        calls = []
        with mock.patch.object(pack_app, 'run', lambda cmd: calls.append(Path(str(cmd[-1])).name) or ''): pack_app.sign(self.app, '-', 'codesign')
        self.assertEqual(calls, ['dmhost', 'Game.app'])


@unittest.skipUnless(sys.platform == 'darwin' and shutil.which('codesign'), 'needs macOS (clang, codesign, sips, iconutil)')
class App(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(dir=TEST_ROOT)).resolve()
        t = cls.tmp
        (t / 'host.c').write_text(HOST_C)
        subprocess.run(['xcrun', 'clang', '-arch', 'arm64', '-o', t / 'dmhost', t / 'host.c'], check=True)
        for d in ('patched', 'romfs/region_common/audio', 'cache/b-0123456789ab', 'profile', 'font', 'aoc/1', 'bin', 'home'): (t / d).mkdir(parents=True)
        for n, b in (('main.patched.bin', b'code'), ('main.fixups.tsv', b'f'), ('main.gates.tsv', b'g'), ('main.cuts.tsv', b'c'), ('main.obs.tsv', b'o'), ('main.changed.tsv', b'w'), ('main.sites.tsv', b's'), ('build_src.sha256', b'h')):
            (t / 'patched' / n).write_bytes(b)
        (t / 'romfs/region_common/audio/edward.bfsar').write_bytes(b'snd')
        (t / 'cache/b-0123456789ab/k_b.metallib').write_bytes(b'lib'); (t / 'cache/b-0123456789ab/inputs.tsv').write_text('# stamp\n')
        (t / 'cache/b-0123456789ab/k_b.json').write_text('{}'); (t / 'cache/b-0123456789ab/k_b.metal').write_text('msl'); (t / 'cache/b-0123456789ab/_b_build.json').write_text('[]')
        (t / 'cache/cas').mkdir()   # the Metal compile cache: not for the app
        for n in ('shader_map.tsv', 'pso_manifest.tsv', 'c1_full.tsv', 'game.tsv'): (t / 'profile' / n).write_text(n)
        (t / 'profile/shader_pairs.tsv').write_text('vertex-key\tpixel-key\n'); (t / 'profile/pso_pairs.tsv').write_text('other-vertex\tother-pixel\n')
        (t / 'font/nintendo_ext.ttf').write_bytes(b'ttf')
        (t / 'aoc/1/x').write_bytes(b'dlc')
        (t / 'pso').mkdir(); (t / 'pso/applegpu_g14s.mtl4a').write_bytes(b'arch'); (t / 'pso/prebuilt.tsv').write_text('chain\t0123456789ab\n'); (t / 'pso/key.x').write_text('not for the app')
        (t / 'env.txt').write_text('# baked in\nDM_BAKED=1\nDM_BOTH=bundle\n')
        (t / 'launcher.json').write_text('{"game": "x", "settings": []}\n')
        subprocess.run(['sips', '-s', 'format', 'jpeg', '-z', '256', '256', '/System/Library/CoreServices/CoreTypes.bundle/Contents/Resources/GenericApplicationIcon.icns',
                        '--out', t / 'icon.jpg'], check=True, capture_output=True)
        (t / 'bin/osascript').write_text('#!/bin/sh\necho "$@" > "$HOME/alert.txt"\nprintf "%s\\0" "$@" > "$HOME/alert.args"\n'
                                       '/usr/bin/osacompile -o "$HOME/alert.scpt" "$1" "$2" 2> "$HOME/alert.error"\n')
        (t / 'bin/osascript').chmod(0o755)
        cls.app = t / 'Game - Test.app'
        cls.args = pack_app.parse([str(cls.app), '--host', str(t / 'dmhost'), '--patched', str(t / 'patched'), '--romfs', str(t / 'romfs'), '--msl', str(t / 'cache/b-0123456789ab'),
                                   '--tables', str(t / 'profile'), '--font', str(t / 'font'), '--aoc', str(t / 'aoc'), '--pso', str(t / 'pso'), '--env-file', str(t / 'env.txt'), '--settings', str(t / 'launcher.json'), '--title-id', TID.lower(),
                                   '--name', 'Game: Test', '--version', '1.0.1', '--lang', 'fr', '--marker', 'region_common/audio/edward.bfsar', '--icon', str(t / 'icon.jpg'),
                                   '--category', 'public.app-category.games'])
        # Bundle variants share the launcher sources. Keep the linker output so each pack can still sign its own copy.
        build_launcher = pack_app.build_launcher
        launcher = t / 'launcher-fixture'
        launcher_inputs = None

        def build_fixture(out, *inputs):
            nonlocal launcher_inputs
            if inputs == launcher_inputs:
                shutil.copy(launcher, out)
            else:
                build_launcher(out, *inputs)
                shutil.copy(out, launcher)
                launcher_inputs = inputs

        cls.enterClassContext(mock.patch.object(pack_app, 'build_launcher', build_fixture))
        with contextlib.redirect_stdout(io.StringIO()): pack_app.pack(cls.args)

    @classmethod
    def tearDownClass(cls): shutil.rmtree(cls.tmp)

    def launch(self, wait=False, app=None, args=(), **env):
        home = self.tmp / 'home'
        e = dict(HOME=str(home), PATH=f'{self.tmp / "bin"}:/usr/bin:/bin', **{'DM_LAUNCHER': '0', **env})   # never the settings window in a test
        if wait: e['STANDIN_WAIT'] = '1'
        return subprocess.Popen([(app or self.app) / 'Contents/MacOS/nxnative', *args], env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def host_run(self):
        out = {}
        for ln in (self.tmp / 'home/host_run.txt').read_text().splitlines():
            k, _, v = ln.partition('='); out[k] = v
        return out

    def test_layout(self):
        c = self.app / 'Contents'
        self.assertFalse(self.app.with_name(self.app.name + '.partial').exists())
        self.assertEqual(sorted(p.name for p in (c / 'MacOS').iterdir()), ['dmhost', 'nxnative'])
        self.assertEqual(sorted(p.name for p in (c / 'Resources/dm').iterdir()),
                         ['c1_full.tsv', 'env.txt', 'font', 'launcher.json', 'main.changed.tsv', 'main.cuts.tsv', 'main.fixups.tsv', 'main.gates.tsv', 'main.obs.tsv', 'main.patched.bin', 'pso_manifest.tsv', 'pso_pairs.tsv',
                          'shader_map.tsv', 'shader_pairs.tsv'])   # the shader pairs: the pipeline prebuild's, without which hybrid draws have no stand-in
        plugins = c / 'PlugIns'
        self.assertEqual([p.name for p in (plugins / 'ShaderLibraries.bundle/Contents/Resources/msl').iterdir()], ['b-0123456789ab.img'])   # the libraries only, as one file, not the compile cache
        sys.path.insert(0, str(Path(__file__).resolve().parents[1])); import romfs
        msl = romfs.Path(plugins / 'ShaderLibraries.bundle/Contents/Resources/msl/b-0123456789ab.img')
        self.assertEqual(sorted(p.name for p in msl.iterdir()), ['inputs.tsv', 'k_b.json', 'k_b.metallib'])
        self.assertEqual((msl / 'k_b.metallib').read_bytes(), b'lib')
        self.assertTrue((plugins / 'GameData.bundle/Contents/Resources/romfs/region_common/audio/edward.bfsar').is_file())
        self.assertTrue((plugins / 'AddOnContent.bundle/Contents/Resources/aoc/1/x').is_file()); self.assertTrue((c / 'Resources/dm/font/nintendo_ext.ttf').is_file())
        self.assertEqual(sorted(p.name for p in (plugins / 'PipelineArchive.bundle/Contents/Resources/pso').iterdir()), ['applegpu_g14s.mtl4a', 'prebuilt.tsv'])   # the pipeline archive and its stamp only
        self.assertEqual((c / 'Resources/AppIcon.icns').read_bytes()[:4], b'icns')
        for name in ('romfs', 'romfs.img', 'msl', 'aoc', 'pso', 'romfs_programs'):
            self.assertFalse((c / 'Resources' / name).exists() or (c / 'Resources' / name).is_symlink())

    def test_control_metadata_packed_for_cache_limits(self):
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as d, mock.patch.object(pack_app, "sign", lambda *a: None), mock.patch("sys.stdout"):
            d = Path(d); control = d / "control.nacp"; control.write_bytes(bytes(0x4000))
            a = types.SimpleNamespace(**vars(self.args)); a.out = str(d / "Metadata.app"); a.control_nacp = str(control)
            pack_app.pack(a)
            self.assertEqual((d / "Metadata.app/Contents/Resources/control.nacp").read_bytes(), bytes(0x4000))

    def test_romfs_overlay_packed_signed_reused_and_merged_at_launch(self):
        m1, m2 = self.tmp / 'overlay_one', self.tmp / 'overlay_two'
        (m1 / 'sub').mkdir(parents=True); (m1 / 'sub/a.txt').write_text('first')
        m2.mkdir(); (m2 / 'b.txt').write_text('second')
        app = self.tmp / 'Modded.app'
        a = types.SimpleNamespace(**vars(self.args)); a.out = str(app); a.icon = None; a.romfs_overlay = [str(m1), str(m2)]
        with contextlib.redirect_stdout(io.StringIO()) as out1:
            pack_app.pack(a)
        self.assertNotIn('reused (inputs unchanged)', out1.getvalue())
        mods_root = app / 'Contents/PlugIns/Mods.bundle/Contents/Resources/mods'
        self.assertEqual((mods_root / '000/sub/a.txt').read_text(), 'first')
        self.assertEqual((mods_root / '001/b.txt').read_text(), 'second')
        subprocess.run(['codesign', '--verify', '--deep', '--strict', app], check=True, capture_output=True)

        # Repeat pack with unchanged overlays reuses the app.
        with contextlib.redirect_stdout(io.StringIO()) as out2:
            pack_app.pack(a)
        self.assertIn('reused (inputs unchanged)', out2.getvalue())

        # Launcher sets DM_ROMFS_OVERLAY to mods/000:mods/001 in priority order.
        p = self.launch(app=app)
        p.communicate(timeout=30)
        self.assertEqual(p.returncode, 7)
        expected_packed = f'{mods_root.resolve()}/000:{mods_root.resolve()}/001'
        self.assertEqual(self.host_run()['DM_ROMFS_OVERLAY'], expected_packed)

        # Runtime DM_ROMFS_OVERLAY (launch env or env.txt) takes precedence ahead of packed mods.
        p2 = self.launch(app=app, DM_ROMFS_OVERLAY='/user/override')
        p2.communicate(timeout=30)
        self.assertEqual(p2.returncode, 7)
        self.assertEqual(self.host_run()['DM_ROMFS_OVERLAY'], f'/user/override:{expected_packed}')

        # Editing an overlay file invalidates reuse and updates Mods.bundle.
        (m1 / 'sub/a.txt').write_text('updated-first')
        with contextlib.redirect_stdout(io.StringIO()) as out3:
            pack_app.pack(a)
        self.assertNotIn('reused (inputs unchanged)', out3.getvalue())
        self.assertEqual((mods_root / '000/sub/a.txt').read_text(), 'updated-first')

    def test_pipeline_pair_tables(self):   # the pipeline prebuild reads them beside DM_NVN_SHMAP: without them it builds nothing, though every shader library is there
        dm = self.app / 'Contents/Resources/dm'
        self.assertEqual((dm / 'shader_pairs.tsv').read_text(), 'vertex-key\tpixel-key\n')
        self.assertEqual((dm / 'pso_pairs.tsv').read_text(), 'other-vertex\tother-pixel\n')

    def test_split_pso_pairs(self):   # a profile without pso_pairs.tsv: the shader split's copy (--pso-pairs); the profile's own wins when it has one
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as d, mock.patch.object(pack_app, 'sign', lambda *a: None), mock.patch('sys.stdout'):
            d = Path(d); (d / 'profile').mkdir(); (d / 'profile/shader_map.tsv').write_text('m'); (d / 'split.tsv').write_text('split-vertex\tsplit-pixel\n')
            a = types.SimpleNamespace(**vars(self.args)); a.out = str(self.tmp / 'Split.app'); a.icon = None; a.tables = str(d / 'profile'); a.pso_pairs = str(d / 'split.tsv')
            pack_app.pack(a)
            self.assertEqual((self.tmp / 'Split.app/Contents/Resources/dm/pso_pairs.tsv').read_text(), 'split-vertex\tsplit-pixel\n')
            a.out = str(self.tmp / 'Own.app'); a.tables = self.args.tables; pack_app.pack(a)
            self.assertEqual((self.tmp / 'Own.app/Contents/Resources/dm/pso_pairs.tsv').read_text(), 'other-vertex\tother-pixel\n')

    def test_info_plist(self):
        p = plistlib.loads((self.app / 'Contents/Info.plist').read_bytes())
        self.assertEqual((p['CFBundleExecutable'], p['CFBundleName'], p['CFBundleIdentifier'], p['CFBundleShortVersionString']), ('nxnative', 'Game: Test', 'org.nxnative.01008cf01baac000', '1.0.1'))
        self.assertEqual((p['DMTitleID'], p['DMLanguage'], p['DMRomfsMarker'], p['CFBundleIconFile']), (TID, 'fr', 'region_common/audio/edward.bfsar', 'AppIcon'))
        self.assertIs(p['LSSupportsGameMode'], False)   # macOS's Game Mode holds the GPU at its lowest clock (frame-rate.md)
        self.assertNotIn('DMSettings', p)   # launcher.json is the single source of truth; no duplicate Info.plist rules
        self.assertRegex(p['DMCommit'], r'^[0-9a-f]{12}(\+dirty)?$')   # the packing checkout (scripts/bug_report.py, the host's start line)
        self.assertEqual(p['DMChain'], '0123456789ab')   # the chain of the libraries packed (msl/b-<chain>)

    def test_library_given_as_its_image(self):
        lib = self.tmp / 'packed/b-0123456789ab'
        shutil.copytree(self.tmp / 'cache/b-0123456789ab', lib)
        self.assertTrue(pack_app.shader_lib.pack(lib, say=lambda s: None))
        self.assertFalse(lib.exists())
        app = self.tmp / 'Image.app'
        with contextlib.redirect_stdout(io.StringIO()):
            pack_app.pack(types.SimpleNamespace(**{**vars(self.args), 'out': str(app), 'msl': f'{lib}.img'}))
        contents = app / 'Contents'
        msl = contents / 'PlugIns/ShaderLibraries.bundle/Contents/Resources/msl'
        self.assertEqual([p.name for p in msl.iterdir()], ['b-0123456789ab.img'])
        self.assertEqual(plistlib.loads((contents / 'Info.plist').read_bytes())['DMChain'], '0123456789ab')
        self.assertFalse((contents / 'Resources/msl').exists() or (contents / 'Resources/msl').is_symlink())
        subprocess.run(['codesign', '--verify', '--deep', '--strict', app], check=True, capture_output=True)

    def test_packed_language_is_the_lists(self):   # --lang a game lacks: the Game language row's default (settings.py: the game's first), with or without the window
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as d:
            listed = Path(d) / 'launcher.json'
            listed.write_text(json.dumps({'game': TID, 'settings': [{'env': 'DM_LANG', 'kind': 'choice', 'section': 'Game', 'label': 'Game language', 'note': '', 'default': 'ja',
                                                                      'options': [['ja', 'Japanese'], ['ko', 'Korean']]}]}))
            a = types.SimpleNamespace(**vars(self.args)); a.settings = str(listed)
            self.assertEqual(pack_app.info_plist(a, '14.0', None)['DMLanguage'], 'ja')   # --lang fr
            a.settings = None
            self.assertEqual(pack_app.info_plist(a, '14.0', None)['DMLanguage'], 'fr')   # no list: --lang as given

    def test_saved_choices(self):
        """launcher.<VAR> in the app's preferences domain and launcher.json's tested defaults share the same precedence on no-window launches:
        launch environment > player env.txt > bundle env.txt > saved choices (ignored with DM_SAVED_CHOICES=0) > launcher.json defaults, without writing preferences"""
        domain = f'org.nxnative.test.{uuid.uuid4().hex}'   # never a real game's domain
        listed = {'schema': 1, 'game': TID, 'settings': [
            {'env': 'DM_FPS_TARGET', 'kind': 'choice', 'section': 'Game', 'label': 'Frame rate', 'note': '', 'default': '60', 'options': [['30', '30 fps'], ['60', '60 fps']]},
            {'env': 'DM_RENDER_SCALE', 'kind': 'range', 'section': 'Game', 'label': 'Render scale', 'note': '', 'default': '1.0', 'min': 0.5, 'max': 1.0, 'step': 0.05},
            {'env': 'DM_FPS_HOLD', 'kind': 'toggle', 'section': 'Performance', 'label': 'Hold', 'note': '', 'default': 'on', 'on': 'on', 'off': 'off'},
            {'env': 'DM_UPSCALER', 'kind': 'choice', 'section': 'Game', 'label': 'Upscaler', 'note': '', 'default': 'metalfx', 'options': [['game', 'Game'], ['metalfx', 'MetalFX']]},
            {'env': 'DM_LANG', 'kind': 'choice', 'section': 'Game', 'label': 'Language', 'note': '', 'default': 'fr', 'options': [['fr', 'French'], ['ja', 'Japanese']]},
            {'env': 'DM_BOTH', 'kind': 'choice', 'section': 'Game', 'label': 'Both', 'note': '', 'default': 'bundle', 'options': [['bundle', 'b'], ['player', 'p'], ['saved', 's']]},
            {'env': 'DM_BAKED', 'kind': 'toggle', 'section': 'Game', 'label': 'Baked', 'note': '', 'default': '1', 'on': '1', 'off': '0'}]}
        sup = self.tmp / f'home/Library/Application Support/nxnative/{TID}'; sup.mkdir(parents=True, exist_ok=True); (sup / 'env.txt').write_text('DM_BOTH=player\n')

        def pack(name, settings):
            (self.tmp / f'{name}.json').write_text(json.dumps(settings))
            a = types.SimpleNamespace(**vars(self.args)); a.out = str(self.tmp / f'{name}.app'); a.icon = None; a.bundle_id = domain; a.settings = str(self.tmp / f'{name}.json')
            with mock.patch.object(pack_app, 'sign', lambda *x: None), mock.patch('sys.stdout'): pack_app.pack(a)
            return self.tmp / f'{name}.app'

        def run(app, args=(), **env):
            p = self.launch(app=app, args=args, **env); out = p.communicate(timeout=30)[0].decode()
            self.assertEqual(p.returncode, 7, out)
            return self.host_run()

        def save(key, *value): subprocess.run(['defaults', 'write', domain, f'launcher.{key}', *value], check=True)
        try:
            app = pack('Saved', listed)
            self.assertNotIn('DMSettings', plistlib.loads((app / 'Contents/Info.plist').read_bytes()))
            for key, value in [('DM_FPS_TARGET', '30'), ('DM_RENDER_SCALE', '0.75'), ('DM_FPS_HOLD', 'maybe'), ('DM_LANG', 'ja'), ('DM_BOTH', 'saved'), ('DM_BAKED', '0')]: save(key, '-string', value)
            save('DM_OPMODE', '-string', '0')   # not one of this build's settings
            r = run(app)   # DM_LAUNCHER=0: saved choices and launcher.json defaults apply without writing preferences
            self.assertEqual((r['DM_FPS_TARGET'], r['DM_RENDER_SCALE'], r['DM_FPS_HOLD'], r['DM_UPSCALER']), ('30', '0.75', 'on', 'metalfx'))   # invalid toggle falls back to default; unset setting gets launcher.json default
            self.assertEqual(r['DM_LANG'], 'ja')   # a saved choice before the packed language
            self.assertEqual((r['DM_BOTH'], r['DM_BAKED']), ('player', '1'))   # the player's env.txt and the bundle's win over a saved choice
            self.assertNotIn('DM_OPMODE', r)
            self.assertEqual((r['DM_ENV_FILE_KEYS'], r['DM_ENV_LAUNCH_KEYS']), ('DM_BOTH DM_BAKED', ''))   # what the settings window keeps: the env files' variables
            self.assertNotEqual(subprocess.run(['defaults', 'read', domain, 'launcher.DM_UPSCALER'], capture_output=True).returncode, 0)   # defaults are not persisted on no-window launch
            r = run(app, DM_FPS_TARGET='60', DM_RENDER_SCALE='0.5', DM_UPSCALER='game')   # a front end's launch overrides win over saved choices and launcher.json defaults, and are not saved
            self.assertEqual((r['DM_FPS_TARGET'], r['DM_RENDER_SCALE'], r['DM_UPSCALER']), ('60', '0.5', 'game'))
            self.assertEqual(r['DM_ENV_LAUNCH_KEYS'], 'DM_FPS_TARGET DM_RENDER_SCALE DM_UPSCALER')   # the window shows them fixed ("Set at launch")
            r = run(app, args=['--no-launcher'], DM_LAUNCHER='1')   # open <app> --args --no-launcher: no window, saved choices + launcher.json defaults
            self.assertEqual((r['DM_FPS_TARGET'], r['DM_UPSCALER']), ('30', 'metalfx'))
            self.assertEqual(subprocess.run(['defaults', 'read', domain, 'launcher.DM_FPS_TARGET'], capture_output=True, text=True).stdout.strip(), '30')
            subprocess.run(['defaults', 'write', domain, 'window.show', '-bool', 'false'], check=True)
            r = run(app, DM_LAUNCHER='1')   # "Show this window at launch" off: same resolved saved choices + launcher.json defaults
            self.assertEqual((r['DM_FPS_TARGET'], r['DM_UPSCALER']), ('30', 'metalfx'))
            subprocess.run(['defaults', 'delete', domain, 'window.show'], check=True)
            r = run(app, DM_SAVED_CHOICES='0')
            self.assertEqual((r['DM_FPS_TARGET'], r['DM_RENDER_SCALE'], r['DM_LANG'], r['DM_UPSCALER']), ('60', '1.0', 'fr', 'metalfx'))
            self.assertEqual(subprocess.run(['defaults', 'read', domain, 'launcher.DM_FPS_TARGET'], capture_output=True, text=True).stdout.strip(), '30')
            save('DM_RENDER_SCALE', '-float', '0.75')   # not a string -> falls back to launcher.json default
            self.assertEqual(run(app)['DM_RENDER_SCALE'], '1.0')
            save('DM_RENDER_SCALE', '-string', ' 0.75')   # a padded number Setting.accepts rejects -> falls back to default
            self.assertEqual(run(app)['DM_RENDER_SCALE'], '1.0')
            save('DM_RENDER_SCALE', '-string', '0x1p-1')   # hex Setting.accepts rejects -> falls back to default
            self.assertEqual(run(app)['DM_RENDER_SCALE'], '1.0')
            listed['settings'][0]['options'] = [['60', '60 fps']]; listed['settings'][0]['default'] = '60'   # a rebuild that no longer offers 30 fps
            r = run(pack('Rebuilt', listed))
            self.assertEqual((r['DM_FPS_TARGET'], r['DM_LANG']), ('60', 'ja'))   # falls back to the new build's tested default; the other saved choices still hold
            self.assertIn('saved choice DM_FPS_TARGET=30 ignored', (self.tmp / f'home/Library/Logs/nxnative/{TID}.log').read_text())
        finally:
            subprocess.run(['defaults', 'delete', domain], capture_output=True)
            Path(os.path.expanduser(f'~/Library/Preferences/{domain}.plist')).unlink(missing_ok=True)

    def test_saved_controls(self):
        """launcher.DM_KEYMAP and launcher.DM_PAD_MAP: saved choices validated whole by input_map_valid() (input_map.h) across both
        apps without launcher.json and apps with launcher.json; launch env > player env.txt > saved choices, and DM_SAVED_CHOICES=0 ignores them."""
        domain = f'org.nxnative.test.{uuid.uuid4().hex}'   # never a real game's domain
        listed = {'schema': 1, 'game': TID, 'settings': [
            {'env': 'DM_FPS_TARGET', 'kind': 'choice', 'section': 'Game', 'label': 'Frame rate', 'note': '', 'default': '60', 'options': [['30', '30 fps'], ['60', '60 fps']]},
        ]}
        (self.tmp / 'controls_settings.json').write_text(json.dumps(listed))
        a = types.SimpleNamespace(**vars(self.args)); a.out = str(self.tmp / 'Controls.app'); a.icon = None; a.bundle_id = domain
        with mock.patch.object(pack_app, 'sign', lambda *x: None), mock.patch('sys.stdout'): pack_app.pack(a)   # no launcher.json
        b = types.SimpleNamespace(**vars(self.args)); b.out = str(self.tmp / 'ControlsWithSettings.app'); b.icon = None; b.bundle_id = domain; b.settings = str(self.tmp / 'controls_settings.json')
        with mock.patch.object(pack_app, 'sign', lambda *x: None), mock.patch('sys.stdout'): pack_app.pack(b)   # with launcher.json (Swift LauncherModel runs too)
        app, app_with_settings = Path(a.out), Path(b.out)
        log = self.tmp / f'home/Library/Logs/nxnative/{TID}.log'

        def run(target=app, **env):
            p = self.launch(app=target, **env); out = p.communicate(timeout=30)[0].decode()
            self.assertEqual(p.returncode, 7, out)
            return self.host_run(), log.read_text()

        def save(key, *value): subprocess.run(['defaults', 'write', domain, f'launcher.{key}', *value], check=True)
        sup_env = self.tmp / f'home/Library/Application Support/nxnative/{TID}/env.txt'
        try:
            r, text = run()
            self.assertEqual((r.get('DM_KEYMAP'), r.get('DM_PAD_MAP')), (None, None))
            save('DM_KEYMAP', '-string', 'A=40,B=38,RUp=126,SL=18'); save('DM_PAD_MAP', '-string', 'A=B,B=A,X=Y,Y=X')
            r, text = run()
            self.assertEqual((r['DM_KEYMAP'], r['DM_PAD_MAP']), ('A=40,B=38,RUp=126,SL=18', 'A=B,B=A,X=Y,Y=X'))
            self.assertIn('launcher: env DM_KEYMAP=A=40,B=38,RUp=126,SL=18 (saved choice)', text)
            # Also verified through Swift LauncherModel (launcher.json present, --no-launcher and window.show=false)
            save('DM_FPS_TARGET', '-string', '30')
            r, text = run(app_with_settings, DM_LAUNCHER='0')
            self.assertEqual((r['DM_FPS_TARGET'], r['DM_KEYMAP'], r['DM_PAD_MAP']), ('30', 'A=40,B=38,RUp=126,SL=18', 'A=B,B=A,X=Y,Y=X'))
            subprocess.run(['defaults', 'write', domain, 'window.show', '-bool', 'false'], check=True)
            r, text = run(app_with_settings, DM_LAUNCHER='1')
            self.assertEqual((r['DM_FPS_TARGET'], r['DM_KEYMAP'], r['DM_PAD_MAP']), ('30', 'A=40,B=38,RUp=126,SL=18', 'A=B,B=A,X=Y,Y=X'))
            subprocess.run(['defaults', 'delete', domain, 'window.show'], check=True)
            # Launch override wins and is recorded in DM_ENV_LAUNCH_KEYS
            r, text = run(app_with_settings, DM_KEYMAP='X=7')
            self.assertEqual((r['DM_KEYMAP'], r['DM_PAD_MAP']), ('X=7', 'A=B,B=A,X=Y,Y=X'))
            self.assertIn('DM_KEYMAP', r['DM_ENV_LAUNCH_KEYS'].split())
            self.assertIn('saved choice DM_KEYMAP=A=40,B=38,RUp=126,SL=18 not used: DM_KEYMAP=X=7 is set', text)
            # Player env.txt wins over saved choice
            sup_env.parent.mkdir(parents=True, exist_ok=True); sup_env.write_text('DM_PAD_MAP=Y=X\n')
            try:
                r, text = run()
                self.assertEqual((r['DM_KEYMAP'], r['DM_PAD_MAP']), ('A=40,B=38,RUp=126,SL=18', 'Y=X'))
                self.assertIn('saved choice DM_PAD_MAP=A=B,B=A,X=Y,Y=X not used', text)
            finally: sup_env.unlink()
            # DM_SAVED_CHOICES=0 ignores saved controls while keeping them stored
            r, text = run(DM_SAVED_CHOICES='0')
            self.assertEqual((r.get('DM_KEYMAP'), r.get('DM_PAD_MAP')), (None, None))
            self.assertIn('saved controls ignored (DM_SAVED_CHOICES=0)', text)
            self.assertEqual(subprocess.run(['defaults', 'read', domain, 'launcher.DM_KEYMAP'], capture_output=True, text=True).stdout.strip(), 'A=40,B=38,RUp=126,SL=18')
            # Shift, Control and Option (56, 58..62) are valid saved DM_KEYMAP targets
            save('DM_KEYMAP', '-string', 'ZR=56,ZL=59,L=58,R=60')
            r, text = run()
            self.assertEqual(r['DM_KEYMAP'], 'ZR=56,ZL=59,L=58,R=60')
            # Invalid values (including Command 54/55, Caps Lock 57, fn 63, and back buttons in DM_KEYMAP) are ignored whole; valid peer still applies
            for bad in ('Q=1', 'A=40,Q=1', 'A=128', 'A=54', 'A=55', 'A=57', 'A=63', 'A=abc', 'A=LUp', 'GL=40'):
                with self.subTest(bad=bad):
                    save('DM_KEYMAP', '-string', bad)
                    r, text = run()
                    self.assertNotIn('DM_KEYMAP', r)
                    self.assertEqual(r['DM_PAD_MAP'], 'A=B,B=A,X=Y,Y=X')
                    self.assertIn(f'saved choice DM_KEYMAP={bad} ignored: the host does not take it', text)
            # Switch 2 GL / GR back buttons are valid sources in DM_PAD_MAP, not targets
            save('DM_PAD_MAP', '-string', 'GL=B,GR=A')
            r, text = run()
            self.assertEqual(r['DM_PAD_MAP'], 'GL=B,GR=A')
            for bad in ('A=40', 'A=LUp', 'SL=A', 'A=GL', 'GL=GR', ''):
                with self.subTest(bad_pad=bad):
                    save('DM_PAD_MAP', '-string', bad)
                    r, text = run()
                    self.assertNotIn('DM_PAD_MAP', r)
                    self.assertIn(f'saved choice DM_PAD_MAP={bad} ignored', text)
            save('DM_PAD_MAP', '-float', '1.5')
            r, text = run()
            self.assertNotIn('DM_PAD_MAP', r)
            self.assertIn('saved choice for DM_PAD_MAP ignored: not a string', text)
        finally:
            subprocess.run(['defaults', 'delete', domain], capture_output=True)
            Path(os.path.expanduser(f'~/Library/Preferences/{domain}.plist')).unlink(missing_ok=True)

    def test_local_users_and_per_user_post_exit_sync(self):
        """Mac launcher reads account.user from app preferences, validates against <DM_SAVE>.users, respects DM_USER and DM_SAVE overrides,
        keeps DM_SAVE on the title's save root (so pso_user.tsv stays shared), and uploads user N's save_userN to save_userN.dmsync on exit."""
        domain = f'org.nxnative.test.{uuid.uuid4().hex}'
        app = self.tmp / 'Users.app'; shutil.rmtree(app, ignore_errors=True)
        args = argparse.Namespace(**{**vars(self.args), 'out': str(app), 'bundle_id': domain})
        with contextlib.redirect_stdout(io.StringIO()): pack_app.pack(args)
        home = self.tmp / 'home-users'; sup = home / f'Library/Application Support/nxnative/{TID}'
        cloud = self.tmp / 'cloud-users'; custom_save = self.tmp / 'custom-save/save'
        (sup / 'save').mkdir(parents=True, exist_ok=True)
        (sup / 'save_user2').mkdir(parents=True, exist_ok=True)
        (sup / 'save/p1.bin').write_bytes(b'user1-data')
        (sup / 'save_user2/p2.bin').write_bytes(b'user2-data')
        (sup / 'save.users').write_text('nxnative-users-2 03\nname 2 Alice\n')
        custom_save.mkdir(parents=True, exist_ok=True)
        (custom_save.parent / 'save.users').write_text('nxnative-users-2 05\nname 3 Carol\n')
        (sup / 'slot').mkdir(parents=True, exist_ok=True)
        (sup / 'slot_user2').mkdir(parents=True, exist_ok=True)
        (sup / 'slot_user2/p2.bin').write_bytes(b'rel-user2-data')
        (sup / 'slot.users').write_text('nxnative-users-2 03\nname 2 Bob\n')
        unrelated_cwd = self.tmp / 'unrelated-cwd'; unrelated_cwd.mkdir(parents=True, exist_ok=True)

        def run(cwd=None, **extra):
            env = dict(HOME=str(home), PATH='/usr/bin:/bin', DM_LAUNCHER='0', **extra)
            p = subprocess.run([app / 'Contents/MacOS/nxnative'], env=env, cwd=cwd, capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, 7, p.stderr)
            return dict(line.split('=', 1) for line in (home / 'host_run.txt').read_text().splitlines() if '=' in line)

        try:
            subprocess.run(['defaults', 'write', domain, 'account.user', '-string', '2'], check=True)
            subprocess.run(['defaults', 'write', domain, 'cloudSaves.folder', '-string', str(cloud)], check=True)
            r = run()
            self.assertEqual(r.get('DM_USER'), '2')
            self.assertEqual(r.get('DM_SAVE'), str(sup / 'save'))
            self.assertEqual(r.get('DM_SAVE_SYNC'), str(cloud))
            self.assertTrue((cloud / TID / 'save_user2.dmsync').is_file())
            self.assertFalse((cloud / TID / 'save.dmsync').exists())
            # Relative DM_SAVE from an unrelated working directory anchors to Application Support before account selection
            r = run(cwd=unrelated_cwd, DM_SAVE='slot', DM_SAVE_SYNC='0')
            self.assertEqual(r.get('DM_SAVE'), str(sup / 'slot'))
            self.assertEqual(r.get('DM_USER'), '2')
            # Relative DM_SAVE from player env.txt also anchors to Application Support
            (sup / 'env.txt').write_text('DM_SAVE=slot\n')
            try:
                r = run(cwd=unrelated_cwd, DM_SAVE_SYNC='0')
                self.assertEqual(r.get('DM_SAVE'), str(sup / 'slot'))
                self.assertEqual(r.get('DM_USER'), '2')
            finally:
                (sup / 'env.txt').unlink(missing_ok=True)
            # Launch DM_USER=1 overrides saved account.user=2 and uploads user 1 to save.dmsync
            r = run(DM_USER='1')
            self.assertEqual(r.get('DM_USER'), '1')
            self.assertTrue((cloud / TID / 'save.dmsync').is_file())
            # Unregistered saved slot (3) or invalid slot (9) falls back to User 1 (DM_USER unset)
            subprocess.run(['defaults', 'write', domain, 'account.user', '-string', '3'], check=True)
            r = run(DM_SAVE_SYNC='0')
            self.assertNotIn('DM_USER', r)
            # DM_SAVE override reads its own <DM_SAVE>.users registry (where slot 3 IS registered)
            r = run(DM_SAVE=str(custom_save), DM_SAVE_SYNC='0')
            self.assertEqual(r.get('DM_SAVE'), str(custom_save))
            self.assertEqual(r.get('DM_USER'), '3')
            subprocess.run(['defaults', 'write', domain, 'account.user', '-string', '9'], check=True)
            r = run(DM_SAVE_SYNC='0')
            self.assertNotIn('DM_USER', r)
        finally:
            subprocess.run(['defaults', 'delete', domain], capture_output=True)
            Path(os.path.expanduser(f'~/Library/Preferences/{domain}.plist')).unlink(missing_ok=True)

    def test_signed(self):   # ad-hoc, both the host and the bundle, never the hardened runtime (it refuses the executable memory the host makes for the game's code)
        for target in (self.app, self.app / 'Contents/MacOS/dmhost'):
            subprocess.run(['codesign', '--verify', '--strict', target], check=True, capture_output=True)
            d = subprocess.run(['codesign', '-dv', target], capture_output=True, text=True).stderr
            self.assertIn('Signature=adhoc', d); self.assertNotIn('runtime', d.split('CodeDirectory', 1)[1].split('\n')[0])

    def test_launch(self):
        home = self.tmp / 'home'; sup = home / f'Library/Application Support/nxnative/{TID}'; logs = home / 'Library/Logs/nxnative'
        sup.mkdir(parents=True, exist_ok=True); (sup / 'env.txt').write_text('DM_BOTH=player\n')
        p = self.launch(DM_LANG='ja'); p.communicate(timeout=30)
        self.assertEqual(p.returncode, 7)   # the host's exit code
        r, res, plugins = self.host_run(), self.app / 'Contents/Resources', self.app / 'Contents/PlugIns'
        self.assertEqual(r['argv0'], str(self.app / 'Contents/MacOS/dmhost')); self.assertEqual(r['argv1'], str(res / 'dm'))
        self.assertEqual((r['DM_ROMFS'], r['DM_MSL_DIR'], r['DM_NVN_SHMAP'], r['DM_FONT_DIR'], r['DM_AOC_DIR']),
                         (str(plugins / 'GameData.bundle/Contents/Resources/romfs'), str(plugins / 'ShaderLibraries.bundle/Contents/Resources/msl'),
                          str(res / 'dm/shader_map.tsv'), str(res / 'dm/font'), str(plugins / 'AddOnContent.bundle/Contents/Resources/aoc')))
        self.assertEqual(r['DM_PSO_BUNDLE'], str(plugins / 'PipelineArchive.bundle/Contents/Resources/pso'))   # the pipeline archive made offline, as the iOS app's main.m sets it
        self.assertEqual(r['DM_NVN_MISSING_KEYS'], str(sup / 'shader_missing.txt'))   # beside the save, not in the log folder: the log is renamed at every start
        self.assertEqual((r['DM_SAVE'], r['DM_TEMP'], r['DM_ROOT'], r['cwd']), (str(sup / 'save'), str(sup / 'temp'), str(sup), str(sup)))   # pso_user.tsv goes beside save/
        self.assertEqual(r['DM_ALBUM_DIR'], str(home / f'Pictures/nxnative/{TID}'))
        self.assertFalse((home / f'Pictures/nxnative/{TID}').exists())   # created lazily on first SaveScreenshot
        self.assertEqual((r['DM_WINDOW'], r['DM_AUDIO'], r['DM_LANG']), ('1', '1', 'ja'))   # the caller's DM_LANG wins over the packed language
        self.assertEqual((r['DM_BAKED'], r['DM_BOTH']), ('1', 'player'))   # the player's env.txt before the bundle's
        self.assertTrue((sup / 'save').is_dir()); self.assertTrue((sup / 'temp').is_dir())
        self.assertIn('standin host output', (logs / f'{TID}.log').read_text())
        p = self.launch(); p.communicate(timeout=30)
        self.assertIn('standin host output', (logs / f'{TID}.prev.log').read_text())
        self.assertEqual(self.host_run()['DM_LANG'], 'fr')   # Info.plist DMLanguage

    def test_missing_shader_outlives_the_logs(self):   # issue #1519: a key a session reported is still there for the next --seen-shaders build after two more starts, which replace both logs
        home, key = self.tmp / 'home', 'a' * 16
        logs = home / 'Library/Logs/nxnative'
        (home / f'Library/Application Support/nxnative/{TID}').mkdir(parents=True, exist_ok=True)
        (home / f'Library/Application Support/nxnative/{TID}/shader_missing.txt').unlink(missing_ok=True)
        for name in (f'{TID}.log', f'{TID}.prev.log'): (logs / name).unlink(missing_ok=True)
        table = self.tmp / 'seen-profile'; table.mkdir(exist_ok=True)
        (table / 'shader_map.tsv').write_text(f'p.bin\t0\tpixel\t{key}\tsrc\np.bin\t1\tpixel\t{"b" * 16}\tsrc\n')
        (table / 'shader_seen.tsv').write_text(f'{"b" * 16}\tpixel\n')
        g = types.SimpleNamespace(table=lambda n: table / n)

        def keys():
            with mock.patch.dict(os.environ, {'HOME': str(home)}), mock.patch.object(nsp, 'say'):
                work = self.tmp / 'no-such-build-folder'
                return nsp.seen_keys(g, self.tmp / 'seen-shader', nsp.seen_logs(work, int(TID, 16)), nsp.seen_lists(work, int(TID, 16)))

        for say in (key, None, None):   # the session that reaches the area, then two starts that report nothing
            p = self.launch(STANDIN_MISSING=say) if say else self.launch(); p.communicate(timeout=30)
            self.assertEqual(p.returncode, 7)
        for name in (f'{TID}.log', f'{TID}.prev.log'): self.assertNotIn(key, (logs / name).read_text())   # both logs have moved on
        shutil.rmtree(self.tmp / 'seen-shader', ignore_errors=True)   # not from the last build's own list
        self.assertEqual(keys(), [key, 'b' * 16])

    def test_sigterm(self):   # forwarded to the host, whose exit code comes back
        p = self.launch(wait=True)
        for _ in range(100):
            if (self.tmp / 'home/host_run.txt').exists() and 'STANDIN_WAIT' in self.host_run(): break
            time.sleep(0.05)
        time.sleep(0.2)
        p.send_signal(signal.SIGTERM); p.communicate(timeout=30)
        self.assertEqual(p.returncode, 3)

    def test_missing_data(self):
        broken = self.tmp / 'Broken.app'; shutil.rmtree(broken, ignore_errors=True)
        subprocess.run(['/bin/cp', '-R', self.app, broken], check=True)
        shutil.rmtree(broken / 'Contents/PlugIns/GameData.bundle/Contents/Resources/romfs')
        (self.tmp / 'home/alert.txt').unlink(missing_ok=True)
        events = self.tmp / 'home/events.jsonl'; events.unlink(missing_ok=True)
        p = subprocess.run([broken / 'Contents/MacOS/nxnative'], env=dict(HOME=str(self.tmp / 'home'), PATH=f'{self.tmp / "bin"}:/usr/bin:/bin', DM_EVENTS=str(events)), capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 1)
        self.assertIn('game data inside this app is missing', (self.tmp / 'home/alert.txt').read_text())
        rows = [json.loads(ln) for ln in events.read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['schema'], rows[0]['ev'], rows[0]['outcome'], rows[0]['title_id'], rows[0]['version']), (1, 'end', 'boot_failed', TID, '1.0.1'))
        self.assertEqual(rows[0]['chain'], '0123456789ab')
        self.assertIsInstance(rows[0]['t'], (int, float))
        self.assertIsInstance(rows[0]['pid'], int)

    def test_smb_link_placeholders_and_resources_env(self):
        # Older apps copied to SMB can leave 1,067-byte XSym regular files in Contents/Resources; launcher reads signed data bundles directly and still passes control.nacp and html.
        broken = self.tmp / 'SMB.app'; shutil.rmtree(broken, ignore_errors=True)
        shutil.copytree(self.app, broken, symlinks=True)
        res, plugins = broken / 'Contents/Resources', broken / 'Contents/PlugIns'
        for name in ('romfs', 'romfs.img', 'msl', 'aoc', 'pso', 'romfs_programs'):
            (res / name).write_bytes(b'XSym\n' + b'0' * 1062)
        (res / 'control.nacp').write_bytes(bytes(0x4000))
        (res / 'html').mkdir()
        (plugins / 'GameDataPrograms.bundle/Contents/Resources/romfs_programs').mkdir(parents=True)
        p = self.launch(app=broken); p.communicate(timeout=30)
        self.assertEqual(p.returncode, 7)
        paths = self.host_run()
        for variable, bundle, name in (('DM_ROMFS', 'GameData', 'romfs'), ('DM_MSL_DIR', 'ShaderLibraries', 'msl'),
                                       ('DM_AOC_DIR', 'AddOnContent', 'aoc'), ('DM_PSO_BUNDLE', 'PipelineArchive', 'pso'),
                                       ('DM_ROMFS_PROGRAMS', 'GameDataPrograms', 'romfs_programs')):
            self.assertEqual(paths[variable], str(plugins / f'{bundle}.bundle/Contents/Resources' / name))
        self.assertEqual(paths['DM_CONTROL_NACP'], str(res / 'control.nacp'))
        self.assertEqual(paths['DM_HTML'], str(res / 'html'))
        # Same when GameData holds a romfs.img image instead of a folder.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1])); import romfs_image
        game_res = plugins / 'GameData.bundle/Contents/Resources'
        romfs_image.pack(game_res / 'romfs', game_res / 'romfs.img')
        shutil.rmtree(game_res / 'romfs')
        p = self.launch(app=broken); p.communicate(timeout=30)
        self.assertEqual(p.returncode, 7)
        self.assertEqual(self.host_run()['DM_ROMFS'], str(game_res / 'romfs.img'))

    def test_legacy_resources_layout_fallback(self):
        # Older pre-data-bundle apps with real folders directly in Contents/Resources still launch cleanly.
        legacy = self.tmp / 'Legacy.app'; shutil.rmtree(legacy, ignore_errors=True)
        shutil.copytree(self.app, legacy)
        res, plugins = legacy / 'Contents/Resources', legacy / 'Contents/PlugIns'
        for bundle, name in (('GameData', 'romfs'), ('ShaderLibraries', 'msl'), ('AddOnContent', 'aoc'), ('PipelineArchive', 'pso')):
            shutil.move(plugins / f'{bundle}.bundle/Contents/Resources' / name, res / name)
        shutil.rmtree(plugins)
        p = self.launch(app=legacy); p.communicate(timeout=30)
        self.assertEqual(p.returncode, 7)
        paths = self.host_run()
        for variable, name in (('DM_ROMFS', 'romfs'), ('DM_MSL_DIR', 'msl'), ('DM_AOC_DIR', 'aoc'), ('DM_PSO_BUNDLE', 'pso')):
            self.assertEqual(paths[variable], str(res / name))

    def test_data_bundles(self):
        # the game's files sit directly in signed nested bundles (Contents/PlugIns/<name>.bundle), with no symlinks in Resources, and the app's signature holds them by hash
        self.assertFalse((Path(self.app) / 'Contents/Resources/romfs').exists() or (Path(self.app) / 'Contents/Resources/romfs').is_symlink())
        self.assertTrue((Path(self.app) / 'Contents/PlugIns/GameData.bundle/Contents/Resources/romfs').is_dir())
        self.assertFalse((Path(self.app) / 'Contents/PlugIns/GameData.bundle/Contents/MacOS').exists())   # data only: no executable
        self.assertEqual(len(json.loads(Path(f'{self.app}.key').read_text())['data']['GameData']), 64)
        subprocess.run(['codesign', '--verify', '--strict', self.app], check=True, capture_output=True)
        seal = plistlib.loads((Path(self.app) / 'Contents/_CodeSignature/CodeResources').read_bytes())['files2']
        self.assertIn('cdhash', seal['PlugIns/GameData.bundle'])
        self.assertFalse(any(k.startswith('PlugIns/GameData.bundle/') for k in seal))

    def test_data_bundles_repacked(self):
        # another host: the data bundles are cloned with their signatures; a data file changed in the app since: its bundle is made again. Each result verifies whole (--deep reads every file)
        out, host = self.tmp / 'Repack.app', self.tmp / 'host-other'
        subprocess.run(['xcrun', 'clang', '-arch', 'arm64', '-O1', '-o', host, self.tmp / 'host.c'], check=True)
        args = argparse.Namespace(**{**vars(self.args), 'out': str(out)})
        def pack():
            with contextlib.redirect_stdout(io.StringIO()) as o: pack_app.pack(args)
            subprocess.run(['codesign', '--verify', '--deep', '--strict', out], check=True, capture_output=True)
            return o.getvalue()
        pack(); args.host = str(host)
        self.assertEqual(pack().count('(reused, signed)'), 4)
        data = out / 'Contents/PlugIns/GameData.bundle/Contents/Resources/romfs/region_common/audio/edward.bfsar'; data.write_bytes(b'snf')
        self.assertEqual(pack().count('(reused, signed)'), 3)
        self.assertEqual(data.read_bytes(), b'snd')

    def test_data_bundles_repacked_after_their_change_times_moved(self):
        # codesign's own record of a large file (CodeResources, files2: its SHA-256) is the digest the key holds for it: after its change time alone moved, as macOS moves a cloned
        # bundle's, the app is reused as it is and the bundle is cloned again with its signature; with other bytes behind the same size and time it is made again
        out, host, romfs = self.tmp / 'Moved.app', self.tmp / 'host-moved', self.tmp / 'romfs-large'
        subprocess.run(['xcrun', 'clang', '-arch', 'arm64', '-O2', '-o', host, self.tmp / 'host.c'], check=True)
        shutil.copytree(self.tmp / 'romfs', romfs)
        large = os.urandom(pack_app.SEAL_READ + 1); (romfs / 'region_common/audio/edward.bfsar').write_bytes(large)
        args = argparse.Namespace(**{**vars(self.args), 'out': str(out), 'romfs': str(romfs)})
        def pack():
            with contextlib.redirect_stdout(io.StringIO()) as o: pack_app.pack(args)
            subprocess.run(['codesign', '--verify', '--deep', '--strict', out], check=True, capture_output=True)
            return o.getvalue()
        def moved():
            for p in (out / 'Contents/PlugIns').rglob('*'):
                if p.is_file(): p.chmod(p.stat().st_mode & 0o7777)
        data = out / 'Contents/PlugIns/GameData.bundle/Contents/Resources/romfs/region_common/audio/edward.bfsar'
        pack()
        self.assertEqual(json.loads(Path(f'{out}.key').read_text())['seals'][str(data.relative_to(out))], hashlib.sha256(large).hexdigest())
        with mock.patch.object(pack_app, 'digest', side_effect=pack_app.digest) as read:
            moved(); self.assertIn('reused (inputs unchanged)', pack())
        self.assertIn(mock.call(data), read.call_args_list)   # read once, for the comparison
        moved(); args.host = str(host)
        self.assertEqual(pack().count('(reused, signed)'), 4)
        st = data.stat(); data.write_bytes(large[::-1]); os.utime(data, ns=(st.st_atime_ns, st.st_mtime_ns)); args.host = str(self.tmp / 'dmhost')
        self.assertEqual(pack().count('(reused, signed)'), 3)
        self.assertEqual(data.read_bytes(), large)

    def test_missing_modules(self):
        for missing in (('main.patched.bin',), ('main.fixups.tsv',), ('main.patched.bin', 'main.fixups.tsv')):
            with self.subTest(missing=missing):
                broken = self.tmp / 'Missing module.app'; shutil.rmtree(broken, ignore_errors=True)
                shutil.copytree(self.app, broken)
                for name in missing: (broken / 'Contents/Resources/dm' / name).unlink()
                home = self.tmp / 'home'
                for name in ('alert.txt', 'host_run.txt'): (home / name).unlink(missing_ok=True)
                p = subprocess.run([broken / 'Contents/MacOS/nxnative'], env=dict(HOME=str(home), PATH=f'{self.tmp / "bin"}:/usr/bin:/bin'),
                                   capture_output=True, text=True, timeout=30)
                self.assertEqual(p.returncode, 1)
                self.assertFalse((home / 'host_run.txt').exists())
                self.assertIn('game data inside this app is missing', (home / 'alert.txt').read_text())

    def test_alert_title(self):
        broken = self.tmp / 'Quoted name.app'; shutil.copytree(self.app, broken)
        title = 'Game "Test" \\ Edition'
        plist = broken / 'Contents/Info.plist'
        info = plistlib.loads(plist.read_bytes()); info['CFBundleName'] = title; plist.write_bytes(plistlib.dumps(info))
        shutil.rmtree(broken / 'Contents/PlugIns/GameData.bundle/Contents/Resources/romfs')
        home = self.tmp / 'home'
        (home / 'alert.scpt').unlink(missing_ok=True)
        p = subprocess.run([broken / 'Contents/MacOS/nxnative'], env=dict(HOME=str(home), PATH=f'{self.tmp / "bin"}:/usr/bin:/bin'),
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 1)
        self.assertTrue((home / 'alert.scpt').exists(), (home / 'alert.error').read_text())
        args = (home / 'alert.args').read_bytes().decode().split('\0')[:-1]
        self.assertEqual(args[2], title)   # data is passed separately from the compiled script
        self.assertIn('game data inside this app is missing', args[3])

    def test_relocated(self):   # run with the entire build folder unavailable
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as dst:
            dst = Path(dst).resolve(); moved = dst / self.app.name; home = dst / 'home'; home.mkdir()
            self.app.rename(moved)
            hidden = self.tmp.with_name(self.tmp.name + '.unavailable')
            try:
                self.tmp.rename(hidden)
                p = subprocess.run([moved / 'Contents/MacOS/nxnative'], env=dict(HOME=str(home), PATH='/usr/bin:/bin'), capture_output=True, timeout=30)
                self.assertEqual(p.returncode, 7)
                ran = (home / 'host_run.txt').read_text()
                self.assertIn(f'argv1={moved}/Contents/Resources/dm\n', ran)
                self.assertIn(f'DM_MSL_DIR={moved}/Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl\n', ran)
                self.assertNotIn(str(self.tmp), ran)
            finally:
                if hidden.exists(): hidden.rename(self.tmp)
                moved.rename(self.app)

    def test_arm32_app_packs_signs_launches_and_checks_inventory(self):
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as src:
            src = Path(src)
            for mod in ('main', 'sdk'):
                (src / f'{mod}.bin').write_bytes(b'img')
                (src / f'{mod}.tr.bin').write_bytes(b'tr')
                (src / f'{mod}.tr.idx').write_bytes(b'idx')
                (src / f'{mod}.fixups.tsv').write_bytes(b'# ARCH\t32\n')
            app = self.tmp / 'Arm32.app'; shutil.rmtree(app, ignore_errors=True)
            a = types.SimpleNamespace(**vars(self.args)); a.patched = str(src); a.out = str(app)
            with contextlib.redirect_stdout(io.StringIO()):
                pack_app.pack(a)
            subprocess.run(['codesign', '--verify', '--deep', '--strict', app], check=True, capture_output=True)
            p = self.launch(app=app); p.communicate(timeout=30)
            self.assertEqual(p.returncode, 7)
            self.assertEqual(self.host_run()['argv1'], f'{app}/Contents/Resources/dm')
            for ext in pack_app.ARM32_MODULE_EXTS:
                with self.subTest(missing=f'main.{ext}'):
                    broken = self.tmp / 'Arm32Missing.app'; shutil.rmtree(broken, ignore_errors=True)
                    shutil.copytree(app, broken)
                    (broken / 'Contents/Resources/dm' / f'main.{ext}').unlink()
                    home = self.tmp / 'home'
                    for name in ('alert.txt', 'host_run.txt'): (home / name).unlink(missing_ok=True)
                    r = subprocess.run([broken / 'Contents/MacOS/nxnative'], env=dict(HOME=str(home), PATH=f'{self.tmp / "bin"}:/usr/bin:/bin'),
                                       capture_output=True, text=True, timeout=30)
                    self.assertEqual(r.returncode, 1)
                    self.assertFalse((home / 'host_run.txt').exists())
                    self.assertIn('game data inside this app is missing', (home / 'alert.txt').read_text())

    def test_pack_missing_fixups(self):
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as src:
            src = Path(src); (src / 'main.patched.bin').write_bytes(b'code')
            a = types.SimpleNamespace(**vars(self.args)); a.patched = str(src); a.out = str(self.tmp / 'Incomplete.app')
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(SystemExit, 'no rewriter fixups'):
                pack_app.pack(a)
            self.assertFalse(Path(a.out).exists())

    def test_pack_bad_archive(self):   # a pipeline archive folder without its archive or stamp is refused before anything is copied
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as src:
            src = Path(src); (src / 'prebuilt.tsv').write_text('chain\t0123456789ab\n')
            a = types.SimpleNamespace(**vars(self.args)); a.pso = str(src); a.out = str(self.tmp / 'NoArchive.app')
            with contextlib.redirect_stdout(io.StringIO()) as o, self.assertRaisesRegex(SystemExit, 'no pipeline archive with its prebuilt.tsv'):
                pack_app.pack(a)
            self.assertEqual(o.getvalue(), ''); self.assertFalse(Path(a.out).exists())

    def test_copies_count_archive(self):   # another volume: the archive's bytes count in the free-space check, which runs before anything is copied
        a = types.SimpleNamespace(**vars(self.args)); a.out = str(self.tmp / 'Full.app')
        msls = sum(p.stat().st_size for pat in pack_app.MSL_FILES for p in Path(a.msl).glob(pat) if p.is_file() and p.name != '_b_build.json')
        pso = sum(p.stat().st_size for pat in pack_app.PSO_FILES for p in Path(a.pso).glob(pat))
        with mock.patch.object(pack_app, 'can_clone', lambda *a: False), mock.patch.object(pack_app, 'tree_bytes', lambda d: 0), \
             mock.patch.object(pack_app.vol_space, 'free_bytes', return_value=(1 << 30) + msls + pso - 1), contextlib.redirect_stdout(io.StringIO()) as o:
            with self.assertRaisesRegex(SystemExit, 'the app needs'): pack_app.pack(a)
        self.assertEqual(o.getvalue(), ''); self.assertFalse(Path(a.out).exists())

    def test_each_source_probed(self):   # the RomFS on the app's volume, the rest on another: only the rest counts in the free-space check
        a = types.SimpleNamespace(**vars(self.args)); a.out = str(self.tmp / 'Split.app')
        romfs, probed, counted = (self.tmp / 'romfs').resolve(), [], []
        def can_clone(src, dst): probed.append(src); return src == romfs
        def tree_bytes(d): counted.append(d); return 0
        lists = sum(p.stat().st_size for d, pats in (('patched', pack_app.MODULE_FILES), ('msl', pack_app.MSL_FILES), ('pso', pack_app.PSO_FILES))
                    for pat in pats for p in (self.tmp / d).glob(pat) if p.is_file() and p.name != '_b_build.json')
        with mock.patch.object(pack_app, 'can_clone', can_clone), mock.patch.object(pack_app, 'tree_bytes', tree_bytes), \
             mock.patch.object(pack_app.vol_space, 'free_bytes', return_value=(1 << 30) + lists - 1), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(SystemExit, 'the app needs'): pack_app.pack(a)
        self.assertEqual(len(probed), 5); self.assertEqual(counted, [(self.tmp / 'aoc').resolve()])

    def test_copies(self):   # another volume (no APFS clone): plain copies, the same layout; a new app replaces the old one whole
        with mock.patch.object(pack_app, 'can_clone', lambda *a: False), mock.patch.object(pack_app, 'sign', lambda *a: None), mock.patch('sys.stdout'):
            a = types.SimpleNamespace(**vars(self.args)); a.out = str(self.tmp / 'Copy.app'); a.icon = None
            (self.tmp / 'Copy.app/Contents/stale').mkdir(parents=True)
            pack_app.pack(a)
        self.assertTrue((self.tmp / 'Copy.app/Contents/PlugIns/GameData.bundle/Contents/Resources/romfs/region_common/audio/edward.bfsar').is_file())
        self.assertFalse((self.tmp / 'Copy.app/Contents/stale').exists()); self.assertFalse((self.tmp / 'Copy.app/Contents/Resources/AppIcon.icns').exists())

    def test_update_prewarm_cli_unavailable_for_non_nvn_and_multi_program(self):
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as d:
            d = Path(d)
            for label, mode in (('vulkan', 'vk'), ('multi_program', 'multi')):
                with self.subTest(case=label):
                    app = d / f'{label}.app'
                    shutil.copytree(self.app, app, symlinks=True)
                    if mode == 'vk':
                        (app / 'Contents/Resources/dm/c1_full.tsv').unlink()
                        for msl in (app / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl', app / 'Contents/Resources/msl'):
                            if msl.is_symlink(): msl.unlink()
                            elif msl.is_dir(): shutil.rmtree(msl)
                        (app / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl/vk').mkdir(parents=True)
                    else:
                        (app / 'Contents/Resources/dm/programs.tsv').write_text('0\texe=@C@/MacOS/dmhost\n')
                    home = d / f'home_{label}'; home.mkdir()
                    r = subprocess.run([app / 'Contents/MacOS/nxnative', '--update-prewarm'],
                                       env={'HOME': str(home), 'PATH': '/usr/bin:/bin'}, capture_output=True, text=True, timeout=30)
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertEqual(json.loads(r.stdout.strip()), {'result': 'unavailable'})
                    self.assertFalse((home / 'Library/Logs/nxnative').exists())


class Script(unittest.TestCase):
    def test_options(self):
        a = nsp.parse_args(['--platform', 'mac-app', '--mac-sign', 'Developer ID Application: X (T)', '-o', '/tmp/x.app'])
        self.assertEqual((a.platform, a.mac_sign, a.out), ('mac-app', 'Developer ID Application: X (T)', '/tmp/x.app'))

    def test_app_name(self):
        self.assertEqual(nsp.mac_app_name('The Legend of Zelda: Echoes of Wisdom'), 'The Legend of Zelda - Echoes of Wisdom')
        self.assertEqual(nsp.mac_app_name('AC/DC'), 'AC - DC'); self.assertEqual(nsp.mac_app_name(':'), 'nxnative')

    def pack_cmd(self, gfx, **kw):
        ran, tmp = [], Path(tempfile.mkdtemp(dir=TEST_ROOT)); self.addCleanup(shutil.rmtree, tmp); self.said = []; self.settings_env = {}
        if kw.get('work'): tmp = kw['work']
        out = tmp / 'G.app'; shutil.rmtree(out, ignore_errors=True)
        def fake_run(cmd, log, env=None, cwd=None, on_line=None, fatal=True):
            ran.append([str(c) for c in cmd])
            if str(cmd[1]).endswith('dm/games/settings.py'):   # the launcher settings, before the packer
                self.settings_env = env; Path(cmd[-1]).write_text('{}'); return
            if str(cmd[1]).endswith('pso_offline.py'):   # pso_offline.py: pair/compute archives and optional --prewarm-host
                if kw.get('pso_runner'):
                    return kw['pso_runner'](cmd, on_line)
                o = Path(cmd[cmd.index('--out') + 1]); o.mkdir(parents=True, exist_ok=True)
                if kw.get('pso_fail'):   # metal-tt failed
                    self.assertFalse(fatal); (o / 'applegpu_g14s.mtl4a.partial').write_bytes(b'half'); return 1
                (o / 'prebuilt.tsv').write_text('chain\t0123456789ab\n')
                if not kw.get('no_bases'):
                    for gpu in cmd[cmd.index('--gpu') + 1].split(','): (o / f'{gpu if gpu.startswith("applegpu_") else "applegpu_" + gpu}.mtl4a').write_bytes(b'arch')
                if kw.get('pso_lines') and on_line:
                    for ln in kw['pso_lines']: on_line(ln)
                return
            (out / 'Contents/MacOS').mkdir(parents=True); (out / 'Contents/MacOS/dmhost').write_bytes(b'x')
            assert on_line is not None
            on_line('step: launcher and host (clones of the game files)')
            on_line(f'app: {out}')
        g = types.SimpleNamespace(table=lambda n: tmp / 'profile' / n, get={'app_category': 'public.app-category.games', 'romfs_marker': 'a/b', **kw.get('profile', {})}.get)
        g.id = '01008CF01BAAC000'
        self.prog = mock.Mock()
        real_run = subprocess.run
        def sw_vers(cmd, *a, **k): return subprocess.CompletedProcess(cmd, 0, '26.1\n', '') if cmd[0] == 'sw_vers' else real_run(cmd, *a, **k)   # pso_offline.os_min_default
        with mock.patch.object(nsp, 'run', fake_run), mock.patch.object(nsp, 'PROG', self.prog), mock.patch.object(subprocess, 'run', sw_vers), mock.patch.object(nsp, 'chain_of', lambda repo: '0123456789ab'), \
             mock.patch.object(nsp, 'mac_gpu_arch', lambda *a: kw.get('arch', 'applegpu_g14s')), mock.patch.object(nsp, 'say', self.said.append):
            nsp.mac_app(sys.executable, REPO, out, 0x01008CF01BAAC000, tmp, tmp / 'ex', tmp / 'patched', tmp / 'dmhost', tmp / 'font', tmp / 'shader/cache' if gfx == 'nvn' else tmp / 'shader',
                        kw.get('aoc'), gfx, 'en-US', g, 'Game', '1.0.0', 'org.nxnative.01008cf01baac000', None, kw.get('sign', ''), {}, tmp, gpus=kw.get('gpus', ''), prebake=kw.get('prebake', False))
        self.pso_cmd = next((c for c in ran if len(c) > 1 and c[1].endswith('pso_offline.py')), None)   # before the packer
        self.settings_cmd = next(c for c in ran if len(c) > 1 and c[1].endswith('dm/games/settings.py'))
        self.pack_cli = ran[-1]
        c = ran[-1]; return {c[i]: c[i + 1] for i in range(3, len(c) - 1) if c[i].startswith('--')}, tmp

    def test_pack_command(self):
        o, tmp = self.pack_cmd('nvn')
        self.assertNotIn('--pso-pairs', o)   # no split copy
        (tmp / 'shader').mkdir(); (tmp / 'shader/pso_pairs.tsv').write_text('v\tf\n')
        o, tmp2 = self.pack_cmd('nvn', work=tmp)
        self.assertEqual(o['--pso-pairs'], str(tmp / 'shader/pso_pairs.tsv'))   # the profile has no pso_pairs.tsv: the split's copy goes in
        o, tmp = self.pack_cmd('nvn')
        self.assertEqual((o['--msl'], o['--romfs'], o['--tables'], o['--title-id'], o['--sign'], o['--marker']),
                         (str(tmp / 'shader/cache/b-0123456789ab'), str(tmp / 'ex/RomFS'), str(tmp / 'profile'), TID, '-', 'a/b'))
        self.assertNotIn('--aoc', o); self.assertNotIn('--icon', o)
        self.assertNotIn('--pso', o)   # no shader pairs: no pipeline archive
        self.assertEqual(o['--settings'], str(tmp / 'app/launcher.json'))   # the launcher settings the Mac front end reads, without the iPhone's own switches
        self.assertEqual(self.settings_cmd[2:], ['01008CF01BAAC000', str(tmp / 'patched'), str(tmp / 'ex/control.nacp'), str(tmp / 'app/launcher.json')])
        self.assertEqual((self.settings_env['SETTINGS_PLATFORM'], self.settings_env['GFXAPI'], self.settings_env['DM_LANG']), ('mac', 'nvn', 'en-US'))
        o, tmp = self.pack_cmd('vulkan', aoc=Path('/x/aoc'), sign='Developer ID Application: X (T)')
        self.assertEqual((o['--msl'], o['--aoc'], o['--sign']), (str(tmp / 'shader/vk'), '/x/aoc', 'Developer ID Application: X (T)'))

    def test_pack_command_forwards_romfs_overlays(self):
        tmp = Path(tempfile.mkdtemp(dir=TEST_ROOT)); self.addCleanup(shutil.rmtree, tmp)
        m1, m2 = tmp / 'mod1', tmp / 'mod2'; m1.mkdir(); m2.mkdir()
        out = tmp / 'Game.app'
        ran = []
        def fake_run(cmd, log, env=None, cwd=None, on_line=None, fatal=True):
            ran.append([str(c) for c in cmd])
            if str(cmd[1]).endswith('dm/games/settings.py'):
                Path(cmd[5]).write_text('{"settings":[]}')
                return
            (out / 'Contents/MacOS').mkdir(parents=True, exist_ok=True); (out / 'Contents/MacOS/dmhost').write_bytes(b'x')
            if on_line: on_line(f'app: {out}')
        g = types.SimpleNamespace(id=TID, table=lambda n: tmp / 'profile' / n, get={}.get)
        with mock.patch.object(nsp, 'run', fake_run), mock.patch.object(nsp, 'PROG', mock.Mock()):
            nsp.mac_app(sys.executable, REPO, out, int(TID, 16), tmp, tmp / 'ex', tmp / 'patched', tmp / 'dmhost', tmp / 'font', tmp / 'shader',
                        None, 'vulkan', 'en-US', g, 'Game', '1.0.0', f'org.nxnative.{TID.lower()}', None, '', {}, tmp, romfs_overlay=f'{m1}:{m2}')
        pack = ran[-1]
        overlays = [pack[i + 1] for i in range(len(pack) - 1) if pack[i] == '--romfs-overlay']
        self.assertEqual(overlays, [str(m1), str(m2)])

    def test_pso_archive(self):   # an NVN game with shader pairs: its pipeline archive for this Mac's GPU, made by pso_offline.py, goes into the app
        tmp = Path(tempfile.mkdtemp(dir=TEST_ROOT)); self.addCleanup(shutil.rmtree, tmp)
        (tmp / 'profile').mkdir(); (tmp / 'profile/shader_pairs.tsv').write_text('v\tf\n')
        o, _ = self.pack_cmd('nvn', work=tmp)
        self.assertEqual(o['--pso'], str(tmp / 'pso/mac'))
        p = self.pso_cmd; self.assertTrue(p[1].endswith('dm/gfx/tools/pso_offline.py'))
        self.assertEqual({p[i]: p[i + 1] for i in range(2, len(p) - 1) if p[i].startswith('--')},
                         {'--game': '01008CF01BAAC000', '--msl': str(tmp / 'shader/cache/b-0123456789ab'), '--out': str(tmp / 'pso/mac'), '--work': str(tmp / 'pso/mac-work'),
                          '--gpu': 'applegpu_g14s', '--platform': 'macos'})
        self.assertFalse(any('does not name this Mac' in m for m in self.said))
        o, _ = self.pack_cmd('nvn', work=tmp, prebake=True, pso_lines=[
            'pso_offline: applegpu_g14s: batch 1/1: 10 bases, compiling or checking cache',
            'pso_offline: applegpu_g14s: batch 1/1: ready (compiled)',
            'pso_offline: applegpu_g14s: merging 1 batches',
            'pso_offline: prewarm: 2 R and M rows', '[RED] pso_offline: prewarm: warning'])
        p = self.pso_cmd; assert p is not None
        self.assertEqual({p[i]: p[i + 1] for i in range(2, len(p) - 1) if p[i].startswith('--')}['--prewarm-host'], str(tmp / 'dmhost'))
        self.assertIn('[RED] pso_offline: prewarm: warning', self.said)
        self.assertIn(mock.call(step='applegpu_g14s: compiling', done=1, total=1, unit='batches'), self.prog.set.call_args_list)
        self.assertIn(mock.call(step='applegpu_g14s: merging 1 batches (metal-pack)'), self.prog.set.call_args_list)
        self.assertIn(mock.call(step='prewarm: 2 R and M rows'), self.prog.set.call_args_list)
        o, _ = self.pack_cmd('nvn', work=tmp, gpus='g18p')   # PSO_GPUS set for the IPA: built as asked, with a note that this Mac's app builds its own bases
        self.assertEqual(o['--pso'], str(tmp / 'pso/mac'))
        self.assertTrue(any('does not name this Mac\'s GPU (applegpu_g14s)' in m for m in self.said))
        o, _ = self.pack_cmd('nvn', work=tmp, gpus='applegpu_g14s,g18p'); self.assertFalse(any('does not name this Mac' in m for m in self.said))
        o, _ = self.pack_cmd('nvn', work=tmp, gpus='none')
        self.assertNotIn('--pso', o); self.assertIsNone(self.pso_cmd)   # --gpu none: no archive, the app builds its bases on its first start
        shutil.rmtree(tmp / 'pso')
        o, _ = self.pack_cmd('nvn', work=tmp, no_bases=True)   # every eligible pair has function constants: pso_offline.py makes no archive, the app is packed without one
        self.assertNotIn('--pso', o); self.assertIsNotNone(self.pso_cmd)
        (tmp / 'pso/mac/._applegpu_g14s.mtl4a').write_bytes(b'detritus')   # AppleDouble detritus is not a pipeline archive
        o, _ = self.pack_cmd('nvn', work=tmp, no_bases=True)
        self.assertNotIn('--pso', o)

    def test_stale_prewarm_and_prewarm_only_without_base_archive(self):
        # 0 offline pairs with real pso_offline.py: without --prewarm-host (or when prewarm has no rows / fails), stale prewarm files are cleared and --pso is omitted;
        # with --prebake and R rows, pso_offline.py builds a valid prewarm-only bundle that pack_app.selected_inputs accepts.
        sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
        import pso_offline as po
        self.assertIs(nsp.PREBAKE, True)   # on by default
        for mode in ('no_prebake', 'prebake_empty_manifest', 'prebake_ok'):
            with self.subTest(mode=mode):
                tmp = Path(tempfile.mkdtemp(dir=TEST_ROOT))
                self.addCleanup(shutil.rmtree, tmp)
                for d in ('profile', 'pso/mac', 'shader/cache/b-0123456789ab', 'ex/RomFS', 'patched', 'font'):
                    (tmp / d).mkdir(parents=True, exist_ok=True)
                (tmp / 'ex/RomFS/a').mkdir(parents=True, exist_ok=True)
                (tmp / 'ex/RomFS/a/b').write_bytes(b'ok')
                (tmp / 'ex/control.nacp').write_bytes(b'nacp')
                (tmp / 'dmhost').write_bytes(b'host')
                (tmp / 'patched/main.patched.bin').write_bytes(b'code')
                (tmp / 'patched/main.fixups.tsv').write_bytes(b'fixups')
                (tmp / 'font/nintendo_ext.ttf').write_bytes(b'font')
                (tmp / 'shader/cache/b-0123456789ab/k.metallib').write_bytes(b'lib')
                (tmp / 'profile/shader_map.tsv').write_text('package\tindex\tstage\tkey\tsource\n')
                (tmp / 'profile/shader_pairs.tsv').write_text('# cover: single-stage padding pairs\nv\tf\n')
                (tmp / 'profile/pso_manifest.tsv').write_text('S\tk\t0\n' if mode == 'prebake_empty_manifest' else 'R\t00aa\n')
                (tmp / 'pso/mac/applegpu_g13s-prewarm-00.mtl4a').write_bytes(b'stale prewarm')
                (tmp / 'pso/mac/applegpu_g13s-prewarm-00.keys').write_bytes(b'DMPSOIX1')
                (tmp / 'pso/mac/prewarm.tsv').write_text('chain\told\n')

                def run_real_pso_offline(cmd, _on_line, prof=tmp / 'profile', host_path=tmp / 'dmhost', lib_path=tmp / 'shader/cache/b-0123456789ab/k.metallib'):
                    args = []
                    skip = False
                    for item in cmd[2:]:
                        if skip:
                            skip = False
                            continue
                        if str(item) == '--game':
                            skip = True
                            continue
                        args.append(str(item))
                    args += ['--pairs', str(prof / 'shader_pairs.tsv'), '--shader-map', str(prof / 'shader_map.tsv'),
                             '--manifest', str(prof / 'pso_manifest.tsv'), '--os-min', '26.0']
                    real_sp = po.subprocess.run
                    def fake_host(subcmd, **kw):
                        subcmd = [str(c) for c in subcmd]
                        if subcmd == [str(host_path.resolve())]:
                            made = Path(kw['env']['DM_PSO_PREBUILD_OUT']); made.mkdir(parents=True, exist_ok=True)
                            vh = hashlib.sha256(lib_path.read_bytes()).hexdigest().upper()
                            (made / 'prewarm_export.json').write_text(json.dumps({
                                'format': 1, 'chain': '0123456789ab', 'depth': 'near=-w', 'lines': 1,
                                'libraries': [{'label': vh, 'path': 'k.metallib'}],
                                'function_descriptors': {'library_function_descriptors': [{'label': 'F0', 'library': vh, 'name': 'main0'}]},
                                'pipelines': [{'kind': 'render_pipeline_descriptors', 'key': '0000000000000001',
                                               'desc': {'vertex_function_descriptor': 'fnd:F0', 'label': 'p0'}}]}))
                            (made / 'prewarm.tsv').write_text('chain\t0123456789ab\ndepth\tnear=-w\nlines\t1\npipelines\t1\n')
                            return subprocess.CompletedProcess(subcmd, 0)
                        if 'metal-tt' in subcmd and '-version' in subcmd:
                            return subprocess.CompletedProcess(subcmd, 0, 'AIR-TT 32023.922\n', '')
                        if 'metal-tt' in subcmd and '-o' in subcmd:
                            Path(subcmd[subcmd.index('-o') + 1]).write_bytes(b'fresh prewarm')
                            return subprocess.CompletedProcess(subcmd, 0)
                        return real_sp(subcmd, **kw)
                    with mock.patch.object(po.subprocess, 'run', fake_host), contextlib.redirect_stdout(io.StringIO()):
                        return po.main(args)

                o, _ = self.pack_cmd('nvn', work=tmp, prebake=(mode != 'no_prebake'), arch='applegpu_g13s', pso_runner=run_real_pso_offline)
                self.assertTrue((tmp / 'pso/mac/prebuilt.tsv').is_file())
                if mode == 'prebake_ok':
                    self.assertEqual(o['--pso'], str(tmp / 'pso/mac'))
                    self.assertEqual((tmp / 'pso/mac/applegpu_g13s-prewarm-00.mtl4a').read_bytes(), b'fresh prewarm')
                else:
                    self.assertNotIn('--pso', o)
                    self.assertIn(mock.call('no archive to bundle'), self.prog.end.call_args_list)
                    self.assertTrue(any('pipeline archive: none' in m for m in self.said))
                    self.assertEqual(list((tmp / 'pso/mac').glob('*-prewarm-*')), [])
                    self.assertFalse((tmp / 'pso/mac/prewarm.tsv').exists())
                pack_app.selected_inputs(pack_app.parse(self.pack_cli[2:]))

    @unittest.skipUnless(shutil.which('xcrun'), 'needs Xcode and Metal')
    def test_prewarm_script_libraries_cut_library(self):   # a specialized function that is not its library's first (main0_z of a depth_mode zero game): metal-tt needs a library of its own for it
        tmp = Path(tempfile.mkdtemp(dir=TEST_ROOT)); self.addCleanup(shutil.rmtree, tmp)
        src = '#include <metal_stdlib>\nusing namespace metal;\nconstant bool dm_border_off [[function_constant(216)]];\nstruct V { float4 p [[position]]; };\n' + ''.join(
            'vertex V %s(uint id [[vertex_id]]) { V o; o.p = float4(float(id), 0, is_function_constant_defined(dm_border_off) && dm_border_off ? %d.5 : 1, 1); return o; }\n' % (e, n)
            for n, e in enumerate(('main0', 'main0_z')))
        (tmp / 'v.metal').write_text(src)
        r = subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', '-c', str(tmp / 'v.metal'), '-o', str(tmp / 'v.air')], capture_output=True, text=True)
        if r.returncode: self.skipTest('no Metal compiler: ' + r.stderr[-200:])
        lib = tmp / 'lib'; lib.mkdir()
        subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(tmp / 'v.air'), '-o', str(lib / 'v_bp.metallib')], check=True, capture_output=True)
        h = hashlib.sha256((lib / 'v_bp.metallib').read_bytes()).hexdigest().upper()
        fds = [{'label': 'A' * 64, 'name': 'main0', 'library': h}, {'label': 'B' * 64, 'name': 'main0_z', 'library': h}]
        out = tmp / 'out'; out.mkdir()
        (out / 'prewarm-00.mtl4-json').write_text(json.dumps({'libraries': [{'label': h, 'path': '_Path_not_available_for_lib_from_data_with_UUID_' + h}], 'function_descriptors': {
            'library_function_descriptors': fds, 'specialized_function_descriptors': [{'label': 'S' + str(i), 'function_descriptor': 'fnd:' + f['label']} for i, f in enumerate(fds)]}}))
        sys.path.insert(0, str(REPO / 'dm/gfx/tools')); import pso_offline as po
        real = po.script_libraries([out / 'prewarm-00.mtl4-json'], lib, out / 'libraries')
        d = json.loads((out / 'prewarm-00.mtl4-json').read_text())
        self.assertEqual({f['name']: f['library'] for f in d['function_descriptors']['library_function_descriptors']}, {'main0': h, 'main0_z': h + '@main0_z'})   # main0_z only
        self.assertEqual({x['label']: Path(x['path']).name for x in d['libraries']}, {h: h + '.metallib', h + '@main0_z': h + '@main0_z.metallib'})
        self.assertEqual(po.constants(real / (h + '@main0_z.metallib')), {'main0_z': ('dm_border_off',)})   # the function alone

    def test_prebake_option(self):
        self.assertTrue(nsp.parse_args(['--platform', 'mac-app', '--prebake']).prebake)
        self.assertIsNone(nsp.parse_args(['--platform', 'mac-app']).prebake)

    def test_pso_archive_failure_is_a_warning(self):   # the archive is an optimization: without it the app builds the bases on its first start
        tmp = Path(tempfile.mkdtemp(dir=TEST_ROOT)); self.addCleanup(shutil.rmtree, tmp)
        (tmp / 'profile').mkdir(); (tmp / 'profile/shader_pairs.tsv').write_text('v\tf\n')
        o, _ = self.pack_cmd('nvn', work=tmp, pso_fail=True)
        self.assertNotIn('--pso', o)   # packed without the archive
        self.assertIn(mock.call('failed, the app is packed without one', warn=True), self.prog.end.call_args_list)   # a warning, not a failed stage
        self.assertNotIn(mock.call(ok=False), self.prog.end.call_args_list)
        self.assertTrue(any(m.startswith('[RED] pipeline archive: pso_offline.py failed') for m in self.said))
        self.assertFalse((tmp / 'pso/mac').exists())   # no half archive left to be picked up

    def test_ipa_build_says_its_archive_failed(self):   # build_ipa.sh's output goes to a log: the console shows this line, which the build going on would otherwise hide
        tmp = Path(tempfile.mkdtemp(dir=TEST_ROOT)); self.addCleanup(shutil.rmtree, tmp); said = []
        with mock.patch.object(nsp, 'say', said.append), mock.patch.object(nsp, 'PROG', mock.Mock()):
            w = nsp.IpaWatch(REPO, tmp, tmp / 'G.ipa'); w.line('[12:00:00] pso_offline: g18p: metal-tt'); w.line('[12:00:01] [RED] pipeline archive: pso_offline.py failed')
        self.assertEqual(said, ['[RED] pipeline archive: pso_offline.py failed'])

    def test_run_not_fatal_returns_the_exit_code(self):
        log = Path(tempfile.mkdtemp(dir=TEST_ROOT)); self.addCleanup(shutil.rmtree, log)
        with mock.patch.object(nsp, 'PROG', mock.Mock()) as prog:
            self.assertEqual(nsp.run([sys.executable, '-c', 'print("last"); raise SystemExit(3)'], log / 'x.log', fatal=False), 3)
            self.assertNotIn(mock.call(ok=False), prog.end.call_args_list)   # the caller ends the stage
            self.assertIn('last', prog.say.call_args[0][0])
            self.assertEqual(nsp.run([sys.executable, '-c', 'pass'], log / 'x.log'), 0)
            with self.assertRaises(nsp.BuildError): nsp.run([sys.executable, '-c', 'raise SystemExit(3)'], log / 'x.log')


class SeenShaders(unittest.TestCase):   # --seen-shaders: the keys, the partial library beside the full one, and what must not happen to either
    CHAIN = '0123456789ab'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=TEST_ROOT)); self.addCleanup(shutil.rmtree, self.tmp)
        self.sh = self.tmp / 'shader'; self.sh.mkdir(); self.logs = self.tmp / 'logs'; self.ran = []; self.said = []
        self.g = types.SimpleNamespace(table=lambda n: self.tmp / n, dir=self.tmp, id='G', get=lambda k, d=None: d)
        (self.tmp / 'shader_map.tsv').write_text('# c\npackage\tindex\tstage\tkey\tsource\n' + ''.join(f'p.bin\t{i}\tvs\t{k}\tsrc\n' for i, k in enumerate(self.keys('a', 'b', 'c', 'd'))))
        (self.tmp / 'shader_seen.tsv').write_text('# the keys\nkey\tstage\n' + ''.join(f'{k}\tpixel\n' for k in self.keys('a', 'f')))   # f: not in this version's map
        for cm in (mock.patch.object(nsp, 'run', self.fake_run), mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'say', self.said.append),
                   mock.patch.object(nsp, 'fingerprint', lambda *a, **k: repr(a)), mock.patch.object(nsp, 'chain_of', lambda repo: self.CHAIN), mock.patch.object(nsp, 'shader_regressions', self.no_call('shader_regressions'))):
            cm.__enter__(); self.addCleanup(cm.__exit__, None, None, None)

    @staticmethod
    def keys(*letters): return [c * 16 for c in letters]

    def no_call(self, what): return lambda *a, **k: self.ran.append([what])

    def fake_run(self, cmd, log, env=None, cwd=None, on_line=None):   # own_compilers.py <pkg> <out> [keys], which leaves one library
        self.ran.append(([str(c) for c in cmd], env))
        log.parent.mkdir(exist_ok=True); log.write_text('shaders 1: ok 1\n')
        d = Path(cmd[3]) / f'b-{self.CHAIN}'; d.mkdir(parents=True, exist_ok=True); (d / 'k_b.metallib').write_bytes(b'x')
        if not cmd[4:]: (d / 'inputs.tsv').write_text('inputs\tI\n')

    def seen(self, *logs): return nsp.seen_keys(self.g, self.sh, logs)

    def build(self, seen=None, pkg='P'):
        self.ran.clear()
        return nsp.build_shaders(sys.executable, REPO, self.sh, REPO / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate', {'WORK': str(self.tmp)}, self.logs, self.g, pkg_key=pkg, mac=True, seen=seen)

    def test_option(self):
        self.assertTrue(nsp.parse_args(['--seen-shaders']).seen_shaders); self.assertFalse(nsp.parse_args(['--no-seen-shaders']).seen_shaders)
        self.assertIsNone(nsp.parse_args([]).seen_shaders); self.assertFalse(nsp.SEEN_SHADERS)   # the default stays the whole map
        with mock.patch.object(nsp, 'PROG', mock.Mock()), mock.patch.object(nsp, 'check_native_python'), self.assertRaisesRegex(nsp.BuildError, 'needs --platform mac or mac-app'):
            nsp.main(nsp.parse_args(['--seen-shaders', str(self.tmp)]))

    def test_keys_from_the_list_and_the_logs(self):
        a, b, c, d = self.keys('a', 'b', 'c', 'd')
        log = self.tmp / 'host.log'; log.write_text(f'[dm] [nvn-mtl] [RED] shader {b} (pixel) failed to load: build the shaders\n[dm] [nvn-mtl] [RED] failed to load shader {c}_b: cannot open /x/{c}_b.metallib\n'
                                                     f'[dm] [RED] failed to load shader {"e" * 16}_b: cannot open\n[RED] failed to load the readable-tile version {d}_b\n')
        self.assertEqual(self.seen(log, self.tmp / 'no-such.log'), [a, b, c])   # e and f are not in the map, and the builder knows only the map's keys
        self.assertEqual((self.sh / 'partial-keys.txt').read_text().split(), [a, b, c])
        self.assertTrue(any('3 of 4 shaders' in m and 'the rest will not draw' in m and '2 that earlier runs reported' in m for m in self.said))

    def test_earlier_additions_stay(self):   # a shader that loads no longer shows in the next log
        a, b, c = self.keys('a', 'b', 'c')
        log = self.tmp / 'host.log'; log.write_text(f'[RED] shader {b} (pixel) failed to load: x\n'); self.assertEqual(self.seen(log), [a, b])
        log.write_text(f'[RED] shader {c} (pixel) failed to load: x\n'); self.assertEqual(self.seen(log), [a, b, c])

    def test_no_key_stops(self):   # the builder takes no keys for the whole map
        (self.tmp / 'shader_seen.tsv').write_text('key\tstage\n' + self.keys('f')[0] + '\tpixel\n')
        with self.assertRaisesRegex(nsp.BuildError, 'build the whole map, without --seen-shaders'): self.seen()

    def test_logs_read(self):
        with mock.patch.dict(os.environ, {'HOME': '/h'}):
            self.assertEqual(nsp.seen_logs(Path('/w'), 0x0400A3A01EE4C000), (Path('/w/run/host.log'), Path('/h/Library/Logs/nxnative/0400A3A01EE4C000.log'), Path('/h/Library/Logs/nxnative/0400A3A01EE4C000.prev.log')))

    def test_lists_read(self):   # the hosts' own lists, which outlast the logs: the run command's and the app's
        with mock.patch.dict(os.environ, {'HOME': '/h'}):
            self.assertEqual(nsp.seen_lists(Path('/w'), 0x0400A3A01EE4C000), (Path('/w/run/shader_missing.txt'), Path('/h/Library/Application Support/nxnative/0400A3A01EE4C000/shader_missing.txt')))

    def test_keys_from_the_hosts_lists(self):
        a, b, c, d = self.keys('a', 'b', 'c', 'd')
        kept = self.tmp / 'shader_missing.txt'; kept.write_text(f'{b}\n{"e" * 16}\n{c[:7]}\n{d}x\n{c}\n{c[:9]}')   # e: another version's key; half-written lines are none
        self.assertEqual(nsp.seen_keys(self.g, self.sh, [], [kept, self.tmp / 'no-such-list.txt']), [a, b, c])
        self.assertTrue(any('2 that earlier runs reported' in m for m in self.said))
        self.assertEqual(kept.read_text(), f'{b}\n{"e" * 16}\n{c[:7]}\n{d}x\n{c}\n{c[:9]}')   # read only: a host may be appending, and another version's build folder reads it too

    def test_partial_library(self):
        a, b = self.keys('a', 'b')
        old = self.sh / 'partial/b-000000000000'; old.mkdir(parents=True); (old / 'old_b.metallib').write_bytes(b'x')   # emptied first: an older chain's, and a key left out now
        with mock.patch.object(nsp, 'chain_tables', self.no_call('chain_tables')), mock.patch.object(nsp, 'prune_stale_chains', self.no_call('prune_stale_chains')), mock.patch.object(nsp, 'prune_shader_cache', self.no_call('prune_shader_cache')), \
             mock.patch.object(nsp, 'stale_shaders', self.no_call('stale_shaders')):
            self.assertEqual(self.build([a, b]), self.sh / 'partial')
            self.assertEqual(len(self.ran), 1, self.ran)   # own_compilers.py alone
            cmd, env = self.ran[0]
            self.assertEqual(cmd[2:], [str(self.sh / 'pkg'), str(self.sh / 'partial'), a, b])
            self.assertEqual((env['DMSH_CAS'], env['DMSH_TARGETS']), (str(self.sh / 'cache'), 'mac')); self.assertNotIn('IOSOUT', env)
            self.assertTrue(Path(env['DMSH_CAS']).is_dir())
            self.assertFalse(old.exists()); self.assertTrue((self.sh / f'partial/b-{self.CHAIN}/k_b.metallib').is_file())
            self.assertFalse((self.sh / f'partial/b-{self.CHAIN}/inputs.tsv').exists()); self.assertFalse((self.tmp / 'c1_full.tsv').exists())   # no stamp: unlisted shaders are not proven safe
            self.assertEqual(self.build([a, b]), self.sh / 'partial'); self.assertEqual(self.ran, [])   # reused
            self.build([a]); self.assertEqual(self.ran[0][0][4:], [a])   # the list is in the reuse key
            self.build([a], 'Q'); self.assertEqual(len(self.ran), 1)   # and the rest of it still counts

    def test_full_library_untouched_by_a_partial_build(self):
        a, = self.keys('a')
        lib = self.sh / f'cache/b-{self.CHAIN}'; lib.mkdir(parents=True); (lib / 'k_b.metallib').write_bytes(b'x'); (lib / 'inputs.tsv').write_text('inputs\tI\n')
        kmac = self.sh / f'mac-b-{self.CHAIN}.key'; kmac.write_text('K\nnote\n')
        self.build([a])
        self.assertEqual(kmac.read_text(), 'K\nnote\n'); self.assertTrue((lib / 'inputs.tsv').is_file()); self.assertTrue((lib / 'k_b.metallib').is_file())

    def test_full_build_mentions_it_and_replaces_the_partial_library(self):
        self.build(self.keys('a'))
        self.assertFalse(any('--seen-shaders builds only' in m for m in self.said))
        with mock.patch.object(nsp, 'chain_tables', lambda *a: True), mock.patch.object(nsp, 'stale_shaders', lambda *a: None), mock.patch.object(nsp, 'prune_stale_chains'), mock.patch.object(nsp, 'prune_shader_cache'):
            self.assertEqual(self.build(), self.sh / 'cache')
        self.assertEqual(self.ran[0][0][2:], [str(self.sh / 'pkg'), str(self.sh / 'cache')])   # no key: the whole map
        self.assertNotIn('DMSH_CAS', self.ran[0][1])
        self.assertTrue(any('building the whole shader map, 4 shaders' in m and '--seen-shaders builds only the 2' in m for m in self.said))
        self.assertFalse((self.sh / 'partial').exists())

    def test_full_build_recovers_partial_cache_written_at_directory_path(self):
        cache = self.sh / 'cache'
        name = 'metallib/mac/abcd.metallib'
        old = nsp.shader_cache.Store(cache)
        try: old.put(name, b'compiled')
        finally: old.close()

        with mock.patch.object(nsp, 'chain_tables', lambda *a: True), mock.patch.object(nsp, 'stale_shaders', lambda *a: None), mock.patch.object(nsp, 'prune_stale_chains'), mock.patch.object(nsp, 'prune_shader_cache'):
            self.assertEqual(self.build(), cache)

        self.assertFalse((self.sh / 'partial-cache.db').exists())
        current = nsp.shader_cache.for_chain(cache, self.CHAIN)
        try: self.assertEqual(current.get(name), b'compiled')
        finally: current.close()

    def test_full_build_of_a_game_without_a_list_says_nothing(self):
        (self.tmp / 'shader_seen.tsv').unlink()
        with mock.patch.object(nsp, 'chain_tables', lambda *a: True), mock.patch.object(nsp, 'stale_shaders', lambda *a: None), mock.patch.object(nsp, 'prune_stale_chains'), mock.patch.object(nsp, 'prune_shader_cache'):
            self.build()
        self.assertFalse(any('--seen-shaders' in m for m in self.said))

    def run_cmd(self, **kw):
        game = self.tmp / 'ex'; game.mkdir(exist_ok=True); (game / 'RomFS').mkdir(exist_ok=True)
        return nsp.mac_run(self.tmp, game, self.tmp / 'patched', self.tmp / 'dmhost', self.tmp / 'font', self.sh / 'partial', None, 'nvn', 'en-US', {}, self.logs, self.g, **kw)

    def test_run_command(self):   # keeps its log for the next partial build; the bases go into an archive of their own, its stamp cleared as the keys may have grown
        self.assertNotIn('tee', self.run_cmd()); self.assertNotIn('DM_PSO_ARCHIVE', self.run_cmd())
        stamp = self.tmp / 'run/pso_archive_partial/prebuilt.tsv'; stamp.parent.mkdir(parents=True); stamp.write_text('chain\n')
        cmd = self.run_cmd(partial=True)
        self.assertTrue(cmd.endswith(f'2>&1 | tee {self.tmp}/run/host.log')); self.assertIn(f'DM_PSO_ARCHIVE={self.tmp}/run/pso_archive_partial', cmd); self.assertFalse(stamp.exists())
        self.assertIn(f'DM_NVN_MISSING_KEYS={self.tmp}/run/shader_missing.txt', cmd); self.assertNotIn('DM_NVN_MISSING_KEYS', self.run_cmd())

    def test_prebuild_keeps_no_missing_keys(self):   # the tool's loads are not what the game asked for: the next partial build must not take them
        (self.tmp / 'shader_pairs.tsv').write_text('v\tf\n'); envs = []
        with mock.patch.object(nsp, 'run', lambda cmd, log, env=None, cwd=None, on_line=None, fatal=True: envs.append(env)):
            cmd = self.run_cmd(partial=True)
        self.assertEqual([e['DM_PSO_PREBUILD'] for e in envs], ['tool']); self.assertNotIn('DM_NVN_MISSING_KEYS', envs[0])
        self.assertIn('DM_NVN_MISSING_KEYS=', cmd)

    def test_run_command_passes_the_runtime_compiler(self):
        python = self.tmp / 'python environment' / 'bin/python3'
        compiler = self.tmp / 'source tree' / 'dmsh_live.py'
        self.assertNotIn('DM_NVN_RUNTIME_COMPILER', self.run_cmd())
        self.assertIn(f"DM_NVN_RUNTIME_PYTHON='{python}'", self.run_cmd(nvn_runtime=(python, compiler)))
        self.assertIn(f"DM_NVN_RUNTIME_COMPILER='{compiler}'", self.run_cmd(nvn_runtime=(python, compiler)))

    def test_pack_takes_the_partial_folder(self):   # the app and its pipeline archive read b-<chain> of the folder build_shaders returned
        ran = []
        def fake_run(cmd, log, env=None, cwd=None, on_line=None, fatal=True):
            ran.append([str(c) for c in cmd])
            if str(cmd[1]).endswith('settings.py'): Path(cmd[-1]).write_text('{}')
            if str(cmd[1]).endswith('pso_offline.py'):
                o = Path(cmd[cmd.index('--out') + 1]); o.mkdir(parents=True, exist_ok=True); (o / 'applegpu_g14s.mtl4a').write_bytes(b'a')
            if on_line: (self.tmp / 'G.app/Contents/MacOS').mkdir(parents=True, exist_ok=True); (self.tmp / 'G.app/Contents/MacOS/dmhost').write_bytes(b'x')
        (self.tmp / 'shader_pairs.tsv').write_text('v\tf\n')
        with mock.patch.object(nsp, 'run', fake_run), mock.patch.object(nsp, 'mac_gpu_arch', lambda *a: 'applegpu_g14s'):
            nsp.mac_app(sys.executable, REPO, self.tmp / 'G.app', 0x01008CF01BAAC000, self.tmp, self.tmp / 'ex', self.tmp / 'patched', self.tmp / 'dmhost', self.tmp / 'font', self.sh / 'partial',
                        None, 'nvn', 'en-US', self.g, 'Game', '1.0.0', 'org.x', None, '', {}, self.tmp)
        lib = str(self.sh / f'partial/b-{self.CHAIN}')
        pso = next(c for c in ran if c[1].endswith('pso_offline.py')); pack = ran[-1]
        self.assertEqual(pso[pso.index('--msl') + 1], lib); self.assertEqual(pack[pack.index('--msl') + 1], lib)


class LastBuildRecordTest(unittest.TestCase):
    def test_save_last_build_writes_shared_json_under_application_support(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            tid = 0x01002CD00A51C000
            with mock.patch.dict(os.environ, {'HOME': str(home)}):
                nsp.save_last_build(
                    tid, Path('/Volumes/Games/Baba'),
                    keys=Path('/Users/test/.switch/prod.keys'),
                    build_root_path=Path('/Volumes/Builds'),
                    build_folder=Path('/Volumes/Builds/01002CD00A51C000_build'),
                    language='ja', exefs_patches='/mods/exefs', romfs_overlay='/mods/romfs1:/mods/romfs2',
                    seen_shaders=True, prebake=False, motion=False,
                )
                dest = nsp.last_build_path(tid)
                self.assertEqual(dest, home / 'Library/Application Support/nxnative/01002CD00A51C000/last_build.json')
                data = json.loads(dest.read_text(encoding='utf-8'))
                self.assertEqual(data['inputPath'], '/Volumes/Games/Baba')
                self.assertEqual(data['keysPath'], '/Users/test/.switch/prod.keys')
                self.assertEqual(data['platform'], 'mac-app')
                self.assertEqual(data['outputPath'], '')
                self.assertEqual(data['buildRoot'], '/Volumes/Builds')
                self.assertEqual(data['buildFolder'], '/Volumes/Builds/01002CD00A51C000_build')
                self.assertEqual(data['language'], 'ja')
                self.assertEqual(data['exefsPatchesDir'], '/mods/exefs')
                self.assertEqual(data['romfsOverlayDir'], '/mods/romfs1:/mods/romfs2')
                self.assertTrue(data['seenShadersOnly'])
                self.assertFalse(data['prebakePipelines'])
                self.assertFalse(data['enableMotion'])

                # Explicit work_dir omits cleanable buildFolder; omitted program is not written
                nsp.save_last_build(tid, Path('/Volumes/Games/Game.nup'), work_dir_path=Path('/tmp/custom_work'))
                data2 = json.loads(dest.read_text(encoding='utf-8'))
                self.assertEqual(data2['inputPath'], '/Volumes/Games/Game.nup')
                self.assertEqual(data2['workDir'], '/tmp/custom_work')
                self.assertNotIn('buildFolder', data2)
                self.assertNotIn('program', data2)

                # Explicit program 0 and nonzero selections are preserved
                nsp.save_last_build(tid, Path('/Volumes/Games/Edition.nup'), program=0)
                data0 = json.loads(dest.read_text(encoding='utf-8'))
                self.assertEqual(data0['program'], 0)
                nsp.save_last_build(tid, Path('/Volumes/Games/Edition.nup'), program=2)
                data_two = json.loads(dest.read_text(encoding='utf-8'))
                self.assertEqual(data_two['program'], 2)


class RuntimeCompilerBundleTest(unittest.TestCase):
    def test_runtime_sources_includes_nso_and_xlate_sources(self):
        gfx_tools = REPO / 'dm/gfx/tools'
        sys.path.insert(0, str(gfx_tools))
        import dmsh_chain

        sources = pack_app.runtime_sources()
        source_set = {p.resolve() for p in sources}
        self.assertIn((REPO / 'dm/tools/nso.py').resolve(), source_set)
        expected_xlate = {p.resolve() for p in dmsh_chain.xlate_source_files()}
        self.assertTrue(expected_xlate.issubset(source_set))
        for p in sources:
            self.assertTrue(p.is_file(), f'missing runtime source: {p}')
            p.relative_to(REPO)

    @unittest.skipUnless(
        sys.platform == 'darwin' and platform.machine() == 'arm64',
        'runs the bundled arm64 macOS shader translator',
    )
    def test_staged_runtime_worker_translates_cold_nvn1_pixel_shader(self):
        gfx_tools = REPO / 'dm/gfx/tools'
        if str(gfx_tools) not in sys.path:
            sys.path.insert(0, str(gfx_tools))
        import dmsh_chain
        interp_spec = importlib.util.spec_from_file_location(
            'test_dmsh_indexed_interp',
            REPO / 'dm/gfx/tests/test_dmsh_indexed_interp.py',
        )
        assert interp_spec is not None and interp_spec.loader is not None
        interp = importlib.util.module_from_spec(interp_spec)
        interp_spec.loader.exec_module(interp)

        with tempfile.TemporaryDirectory(prefix='nxnative-runtime-bundle-') as td:
            tmp = Path(td)
            staged = tmp / 'nvn-compiler'
            for src in pack_app.runtime_sources():
                dst = staged / src.relative_to(REPO)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(src, dst)

            profile = tmp / 'profile'
            profile.mkdir()
            (profile / 'game.tsv').write_text(
                f'title_id\t{TID}\n'
                'name\tRuntime Compiler Smoke\n'
                'shader_groups\t/live=live\n'
                'shader_note\tRuntime compiler smoke shaders\n'
            )
            (profile / 'shader_facts.tsv').write_text('# empty facts\n')

            body = interp.maxwell_fragment({0: 2, 1: 2, 2: 2}, indexed=False)
            code = struct.pack('<I44x', 0x12345678) + body
            control = bytearray(0x880)
            struct.pack_into('<I', control, 0, 0x98761234)
            struct.pack_into('<I', control, 0x20, 0x880)
            struct.pack_into('<I', control, 0x700, len(code))
            struct.pack_into('<I', control, 0x704, len(code))
            key = hashlib.sha256(bytes(control) + code).hexdigest()[:16]

            request = tmp / 'request'
            request.mkdir()
            (request / 'control').write_bytes(control)
            (request / 'code').write_bytes(code)
            cache = tmp / 'cache'

            env = dict(os.environ)
            env.pop('PYTHONPATH', None)
            env['DM_NVN_RUNTIME_SOURCE'] = '1'
            worker = staged / 'dm/gfx/tools/dmsh_live.py'
            res = subprocess.run(
                [sys.executable, '-B', str(worker), str(profile), str(cache), dmsh_chain.version(), str(request), key],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(res.returncode, 0, f'worker failed:\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}')
            result = json.loads((request / 'result.json').read_text())
            self.assertEqual(result['stage'], 'pixel')
            out_dir = Path(result['directory'])
            self.assertTrue((out_dir / f'{key}_b.runtime.metal').is_file())
            self.assertTrue((out_dir / f'{key}_b.json').is_file())
            self.assertGreater((out_dir / f'{key}_b.runtime.metal').stat().st_size, 0)
            self.assertGreater((out_dir / f'{key}_b.json').stat().st_size, 0)


if __name__ == '__main__':
    unittest.main()
