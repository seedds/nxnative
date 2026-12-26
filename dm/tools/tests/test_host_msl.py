"""Exercise the host/test Makefiles with a fake Metal compiler: deployment targets, toolchain recovery and incremental builds, without a GPU or game files."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
GAME = '010015100B514000'
DRY = 'clang -O2 -c main.c -o gen/obj/host/main.c.o\nclang -O2 -o gen/dmhost gen/obj/host/main.c.o -framework Metal\ndsymutil gen/dmhost\n'   # make -n's host lines


def script(name):
    spec = importlib.util.spec_from_file_location(name, REPO / 'scripts' / (name + '.py'))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class HostMSL(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ('dm/host/Makefile', 'dm/mac/min_os.mk', 'dm/gfx/tests/Makefile', 'dm/gfx/tools/host_msl.py', f'dm/games/{GAME}/game.tsv'):
            dst = self.root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / name, dst)
        (self.root / 'dm/third_party/libvpx').mkdir(parents=True)
        self.source = self.root / 'dm/gfx/msl/clear.metal'
        self.source.parent.mkdir(parents=True)
        self.source.write_text('kernel void clear() {}\n')
        tools = self.root / 'bin'
        tools.mkdir()
        compiler = tools / 'xcrun'
        compiler.write_text(f'#!{sys.executable}\n' + textwrap.dedent('''\
            import json, os, pathlib, sys
            args = sys.argv[1:]
            if '--show-sdk-path' in args:
                print(os.environ['TEST_METAL_SDK'])
            elif '--version' in args:
                if os.environ.get('TEST_POISONED_CACHE') and '--kill-cache' not in args:
                    sys.exit(1)
                version = os.environ['TEST_METAL_VERSION']
                if not version: sys.exit(1)
                print(version)
            else:
                with open(os.environ['TEST_METAL_LOG'], 'a') as f:
                    f.write(json.dumps(args) + '\\n')
                pathlib.Path(args[args.index('-o') + 1]).write_bytes(b'compiled library')
            '''))
        compiler.chmod(0o755)
        self.log = self.root / 'compiles.jsonl'
        self.env = dict(os.environ, PATH=str(tools) + os.pathsep + os.environ['PATH'],
                        TEST_METAL_VERSION='Metal test compiler 1', TEST_METAL_SDK='/sdk/1', TEST_METAL_LOG=str(self.log))
        self.header = self.root / 'dm/host/gen/msl-macosx/host_msl_gen.h'

    def make(self, *args, gfx=False):
        target = '../../host/gen/msl-macosx/host_msl_gen.h' if gfx else 'host_msl'
        p = subprocess.run(['make', '-s', '-C', 'dm/gfx/tests' if gfx else 'dm/host', f'GAME={GAME}', target, *args],
                           cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def compiles(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def host_dirs(self, dirs):
        for d in dirs: (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / 'dm/games/game.py').touch()

    def test_mac_and_ios_use_their_deployment_targets(self):
        self.make()
        minimum = (self.root / 'dm/mac/min_os.mk').read_text().split('MACOS_MIN := ')[1].split()[0]
        self.assertIn(f'-mmacosx-version-min={minimum}', self.compiles()[-1])
        self.make('MSL_SDK=iphoneos')
        self.assertIn('-mios-version-min=26.0', self.compiles()[-1])
        self.assertIn('iphoneos', self.compiles()[-1])

    def test_compiler_installation_recovers_without_cleaning(self):
        self.env['TEST_METAL_VERSION'] = ''
        self.make()
        self.assertIn('#define HOST_MSL_COMPILER "none"', self.header.read_text())
        self.assertEqual(self.compiles(), [])
        self.env['TEST_METAL_VERSION'] = 'Metal test compiler 1'

    def test_poisoned_xcrun_cache_recovers_with_kill_cache(self):
        self.env['TEST_POISONED_CACHE'] = '1'
        self.make()
        self.assertIn('#define HOST_MSL_COMPILER "Metal test compiler 1"', self.header.read_text())
        self.assertEqual(len(self.compiles()), 1)
        self.make()
        self.assertEqual(len(self.compiles()), 1)
        self.assertNotIn('#define HOST_MSL_COMPILER "none"', self.header.read_text())

    def test_gfx_tests_also_recheck_a_source_only_header(self):
        self.env['TEST_METAL_VERSION'] = ''
        self.make(gfx=True)
        self.env['TEST_METAL_VERSION'] = 'Metal test compiler 1'
        self.make(gfx=True)
        self.assertEqual(len(self.compiles()), 1)

    def test_unchanged_inputs_preserve_header_and_skip_compilation(self):
        self.make()
        before = self.header.stat().st_mtime_ns
        self.make()
        self.make(gfx=True)
        self.assertEqual(len(self.compiles()), 1)
        self.assertEqual(self.header.stat().st_mtime_ns, before)

    def test_compiler_sdk_target_and_source_changes_recompile(self):
        self.make()
        self.env['TEST_METAL_VERSION'] = 'Metal test compiler 2'
        self.make()
        self.assertEqual(len(self.compiles()), 2)
        self.env['TEST_METAL_SDK'] = '/sdk/2'
        self.make()
        self.assertEqual(len(self.compiles()), 3)
        self.make('MACOS_MIN=26.7')
        self.assertEqual(len(self.compiles()), 4)
        self.assertIn('-mmacosx-version-min=26.7', self.compiles()[-1])
        before = self.source.stat()
        self.source.write_text('kernel void clear_changed() {}\n')
        os.utime(self.source, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.make('MACOS_MIN=26.7')
        self.assertEqual(len(self.compiles()), 5)

    def test_regress_cache_refreshes_shaders_before_reusing_a_host(self):
        regress = script('regress')
        self.host_dirs(script('build_ipa_from_nsp').HOST_DIRS)
        tree = NS(path=self.root, id='candidate')
        game = NS(id=GAME, env=lambda tree: self.env, profile_dir=lambda tree: self.root / f'dm/games/{GAME}')
        real_run = subprocess.run
        builds = []
        built_bin = self.root / f'dm/host/gen/{GAME}/dmhost'

        def run(cmd, **kw):
            if cmd[0] == 'make':
                if '-n' in cmd:
                    return NS(returncode=0, stdout='', stderr='')
                if f'gen/{GAME}/dmhost' in cmd:
                    p = real_run(['make', '-s', f'GAME={GAME}', 'host_msl'], cwd=kw['cwd'], env=kw['env'], capture_output=True, text=True)
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                    hdr = self.header.read_bytes()
                    if not built_bin.is_file() or built_bin.read_bytes() != hdr:
                        builds.append(cmd)
                        built_bin.parent.mkdir(parents=True, exist_ok=True)
                        built_bin.write_bytes(hdr)
                return NS(returncode=0, stdout='', stderr='')
            return real_run(cmd, **kw)

        with patch.object(regress, 'game_root', return_value=self.root / 'regress'), patch.object(regress, 'say'), patch.object(regress.subprocess, 'run', side_effect=run):
            self.env['TEST_METAL_VERSION'] = ''
            _, source_key, _ = regress.host_for(tree, game, 1)
            self.env['TEST_METAL_VERSION'] = 'Metal test compiler 1'
            _, compiled_key, _ = regress.host_for(tree, game, 1)
            self.assertNotEqual(compiled_key, source_key)
            self.assertEqual(regress.host_for(tree, game, 1)[1], compiled_key)
            self.assertEqual(len(builds), 2)
            self.source.write_text('kernel void changed() {}\n')
            _, changed_key, _ = regress.host_for(tree, game, 1)
            self.assertNotEqual(changed_key, compiled_key)
            tool = self.root / 'dm/gfx/tools/host_msl.py'
            tool.write_text(tool.read_text() + '\n# changed generator\n')
            self.assertNotEqual(regress.host_for(tree, game, 1)[1], changed_key)
            self.assertEqual(len(builds), 4)

    def test_nsp_packer_generates_and_fingerprints_the_header(self):
        nsp = script('build_ipa_from_nsp')
        self.host_dirs(nsp.HOST_DIRS)
        real_run = subprocess.run
        out = self.root / 'packed/dmhost'
        logs = self.root / 'logs'
        logs.mkdir()
        builds = []

        def run(cmd, log, env=None, cwd=None):
            if 'gen/dmhost' in cmd:   # the universal host itself (make gen/dmhost), which the script copies to out
                self.assertTrue(self.header.is_file(), 'the host build needs the header the key fingerprints')
                builds.append(cmd)
                built = self.root / 'dm/host/gen/dmhost'; built.parent.mkdir(parents=True, exist_ok=True); built.write_bytes(b'host executable')
            else:
                self.assertIn('host_headers', cmd)
                p = real_run(['make', '-s', f'GAME={GAME}', 'host_msl'], cwd=cwd, env=env, capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

        def command(cmd, **kw):
            return NS(returncode=0, stdout=DRY if cmd[0] == 'make' else 'test toolchain', stderr='')

        with patch.object(nsp, 'apple_silicon', return_value=True), patch.object(nsp, 'run', side_effect=run), patch.object(nsp.subprocess, 'run', side_effect=command):
            self.env['TEST_METAL_VERSION'] = ''
            nsp.build_mac_host(self.root, out, self.env, logs, NS(id=GAME))
            nsp.build_mac_host(self.root, out, self.env, logs, NS(id=GAME))
            self.assertEqual(len(builds), 1)
            self.env['TEST_METAL_VERSION'] = 'Metal test compiler 1'
            nsp.build_mac_host(self.root, out, self.env, logs, NS(id=GAME))
            self.assertEqual(len(builds), 2)
            self.source.write_text('kernel void changed() {}\n')
            nsp.build_mac_host(self.root, out, self.env, logs, NS(id=GAME))
            self.assertEqual(len(builds), 3)

    def test_decoder_identity_normalizes_only_chain_and_verifies_executable(self):
        nsp = script('build_ipa_from_nsp')
        self.host_dirs(nsp.HOST_DIRS)
        out = self.root / 'packed/dmhost'; logs = self.root / 'logs'; logs.mkdir()
        chain = self.root / nsp.CHAIN_H; chain.write_text('#define DMSH_CHAIN "aaaaaaaaaaaa"\n')
        decoder = self.root / 'dm/host/hle_oodle.c'; decoder.write_text('void decode(void) {}\n')
        profile_tsv = self.root / f'dm/host/gen/{GAME}/game_profile.tsv'; profile_tsv.parent.mkdir(parents=True); profile_tsv.write_text('[program 0]\nid\t' + GAME + '\n')
        toolchain, builds = ['compiler 1'], []
        def run(cmd, log, env=None, cwd=None):
            if 'gen/dmhost' in cmd:
                builds.append(cmd)
                built = self.root / 'dm/host/gen/dmhost'; built.parent.mkdir(parents=True, exist_ok=True); built.write_bytes(f'host {len(builds)}'.encode())
        def command(cmd, **kw):
            return NS(returncode=0, stdout=DRY if cmd[0] == 'make' else toolchain[0], stderr='')
        with patch.object(nsp, 'apple_silicon', return_value=True), patch.object(nsp, 'run', side_effect=run), patch.object(nsp.subprocess, 'run', side_effect=command):
            def build(): return nsp.build_mac_host(self.root, out, self.env, logs, NS(id=GAME))
            build()
            record = out.with_name(out.name + '.decoder.json')
            self.assertTrue(record.is_file(), 'a managed host needs verified decoder provenance')
            self.assertEqual(out.with_name('game_profile.tsv').read_text(), profile_tsv.read_text())
            first = nsp.decoder_host_key(out)
            self.assertIsNotNone(first)
            # Editing game_profile.tsv updates the sidecar TSV without recompiling dmhost or changing decoder identity.
            profile_tsv.write_text('[program 0]\nid\t' + GAME + '\nfps_max\t120\n'); build()
            self.assertEqual(len(builds), 1, 'profile-only edits must not recompile universal dmhost')
            self.assertEqual(nsp.decoder_host_key(out), first)
            self.assertIn('fps_max\t120', out.with_name('game_profile.tsv').read_text())
            chain.write_text('#define DMSH_CHAIN "bbbbbbbbbbbb"\n'); build()
            self.assertEqual(nsp.decoder_host_key(out), first)
            self.assertEqual(len(builds), 2, 'the runtime host still rebuilds for a new chain')
            for change in (lambda: decoder.write_text('void decode(void) { fixed(); }\n'),
                           lambda: toolchain.__setitem__(0, 'compiler 2'),
                           lambda: chain.write_text(chain.read_text() + '#define OTHER_INPUT 1\n')):
                before = nsp.decoder_host_key(out)
                change(); build()
                self.assertNotEqual(nsp.decoder_host_key(out), before)
            before = nsp.decoder_host_key(out)
            out.write_bytes(b'replaced without rebuilding')
            self.assertIsNone(nsp.decoder_host_key(out))
            build(); self.assertEqual(nsp.decoder_host_key(out), before)
            record.write_text('[]')
            self.assertIsNone(nsp.decoder_host_key(out))
            build(); self.assertEqual(nsp.decoder_host_key(out), before)
            record.unlink()
            self.assertIsNone(nsp.decoder_host_key(out))
            build(); self.assertEqual(nsp.decoder_host_key(out), before)

    def test_build_mac_host_tracks_cpp_spirv_cross_header_bytes_and_clears_ccache_on_dry_run(self):
        nsp = script('build_ipa_from_nsp')
        self.host_dirs(nsp.HOST_DIRS)
        out = self.root / 'packed/dmhost'; logs = self.root / 'logs'; logs.mkdir()
        vk_cpp = self.root / 'dm/gfx/vk/vk_spirv.cpp'; vk_cpp.write_bytes(b'int a = 1;\n')
        sc_cpp = self.root / 'dm/third_party/spirv-cross/spirv_msl.cpp'; sc_cpp.parent.mkdir(parents=True); sc_cpp.write_bytes(b'int b = 1;\n')
        sc_hpp = self.root / 'dm/third_party/spirv-cross/spirv_msl.hpp'; sc_hpp.write_bytes(b'#define S 1\n')
        vk_hdr = self.root / 'dm/third_party/vulkan-headers/include/vulkan/vulkan_core.h'; vk_hdr.parent.mkdir(parents=True); vk_hdr.write_bytes(b'#define V 1\n')
        sc_lib = self.root / 'dm/host/gen/spirv_cross/libspirv_cross.a'
        builds, dry_cmds = [], []

        def run(cmd, log, env=None, cwd=None):
            if 'gen/dmhost' in cmd:
                builds.append(cmd)
                built = self.root / 'dm/host/gen/dmhost'; built.parent.mkdir(parents=True, exist_ok=True)
                built.write_bytes(f'host {len(builds)}'.encode())
            else:
                self.assertIn('gen/spirv_cross/libspirv_cross.a', cmd)
                sc_lib.parent.mkdir(parents=True, exist_ok=True)
                sc_lib.write_bytes(sc_cpp.read_bytes() + sc_hpp.read_bytes())

        def command(cmd, **kw):
            if cmd[0] == 'make':
                dry_cmds.append(cmd)
                self.assertIn('CCACHE=', cmd)
                return NS(returncode=0, stdout=DRY, stderr='')
            return NS(returncode=0, stdout='test toolchain', stderr='')

        env = dict(self.env, CCACHE='ccache')
        with patch.object(nsp, 'apple_silicon', return_value=True), patch.object(nsp, 'run', side_effect=run), patch.object(nsp.subprocess, 'run', side_effect=command):
            nsp.build_mac_host(self.root, out, env, logs, NS(id=GAME))
            nsp.build_mac_host(self.root, out, env, logs, NS(id=GAME))
            self.assertEqual(len(builds), 1, 'unchanged inputs should reuse')
            for label, mutate in (
                ('vk_spirv.cpp', lambda: vk_cpp.write_bytes(b'int a = 2;\n')),
                ('spirv_msl.cpp via libspirv_cross.a', lambda: sc_cpp.write_bytes(b'int b = 2;\n')),
                ('spirv_msl.hpp same-size edit', lambda: sc_hpp.write_bytes(b'#define S 2\n')),
                ('vulkan_core.h same-size edit', lambda: vk_hdr.write_bytes(b'#define V 2\n')),
            ):
                before = len(builds)
                mutate()
                nsp.build_mac_host(self.root, out, env, logs, NS(id=GAME))
                self.assertEqual(len(builds), before + 1, label)
            self.assertTrue(dry_cmds)


if __name__ == '__main__':
    unittest.main()
