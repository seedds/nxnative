"""Direct image extraction, bounded archive reads and the build tools' image inputs."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

REPO = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(REPO / 'dm/tools'), str(REPO / 'dm/gfx/tools')]
import romfs
import romfs_image


class ReadImage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.src = self.root / 'files'; self.src.mkdir()
        (self.src / 'data/empty').mkdir(parents=True)
        (self.src / 'a').write_bytes(b'prefix!')
        self.data = b'\x03\x02\x23\x07' + b'ABC\0' * 20000
        (self.src / 'data/archive').write_bytes(self.data)
        (self.src / 'data/zero').touch()
        (self.src / 'data/test.vert').write_text('#version 320 es\nvoid main() {}')
        with zipfile.ZipFile(self.src / 'data/game.zip', 'w') as z: z.writestr('member', b'archive member')
        self.image = self.root / 'RomFS.img'; romfs_image.pack(self.src, self.image)
        self.virtual = romfs.Path(self.image)

    def test_metadata_paths_and_normal_output_paths(self):
        self.assertTrue(self.virtual.is_dir()); self.assertFalse(self.virtual.is_file())
        self.assertEqual((self.virtual / 'data/archive').read_bytes(), self.data)
        self.assertEqual((self.virtual / 'data/test.vert').read_text(), '#version 320 es\nvoid main() {}')
        actual = sorted((p.relative_to(self.src).as_posix(), p.is_dir(), p.stat().st_size if p.is_file() else 0) for p in self.src.rglob('*'))
        virtual = sorted((p.relative_to(self.virtual).as_posix(), p.is_dir(), p.stat().st_size if p.is_file() else 0) for p in self.virtual.rglob('*'))
        self.assertEqual(virtual, actual)
        self.assertEqual([p.relative_to(self.virtual).as_posix() for p in sorted(self.virtual.rglob('*.vert'))],
                         [p.relative_to(self.src).as_posix() for p in sorted(self.src.rglob('*.vert'))])
        self.assertFalse((self.virtual / 'missing').exists())
        with self.assertRaises(FileNotFoundError): (self.virtual / 'missing').read_bytes()
        with self.assertRaises(OSError): (self.virtual / 'data/archive').open('wb')
        with romfs.open(self.root / 'output', 'wb') as f: f.write(b'normal output')
        self.assertEqual((self.root / 'output').read_bytes(), b'normal output')

    def test_image_children_is_lazy_and_validates_directory_eagerly(self):
        img = romfs.Image(self.image)
        children = img.children(0)
        self.assertIs(iter(children), children)
        first = next(children)
        self.assertEqual(first[0], 'a')
        self.assertEqual([name for name, _ in img.children(0)], ['a', 'data'])
        with self.assertRaises(NotADirectoryError): img.children(img.find('a'))

    @unittest.skipUnless(hasattr(os, 'pread'), 'descriptor reuse requires os.pread')
    def test_scan_reuses_descriptors_and_closes_the_backing_on_error(self):
        with patch.object(romfs._os, 'dup', wraps=romfs._os.dup) as duplicate:
            with self.assertRaisesRegex(RuntimeError, 'stop scan'), romfs.reuse_descriptors([self.image]):
                with romfs.open(self.image / 'a', 'rb') as a, romfs.open(self.image / 'data/archive', 'rb') as b:
                    self.assertNotEqual(a.fileno(), b.fileno())
                    self.assertEqual((a.read(), b.read()), (b'prefix!', self.data))
                self.assertEqual(duplicate.call_count, 2)
                backing = duplicate.call_args.args[0]
                self.assertEqual([call.args[0] for call in duplicate.call_args_list], [backing, backing])
                raise RuntimeError('stop scan')
            with self.assertRaises(OSError): os.fstat(backing)
            self.assertEqual((self.virtual / 'a').read_bytes(), b'prefix!')
            self.assertEqual(duplicate.call_count, 2)

    def test_scan_does_not_use_a_replaced_images_backing_descriptor(self):
        with romfs.reuse_descriptors([self.image]):
            self.assertEqual((self.virtual / 'a').read_bytes(), b'prefix!')
            (self.src / 'a').write_bytes(b'replaced')
            romfs_image.pack(self.src, self.image)
            self.assertEqual((self.virtual / 'a').read_bytes(), b'replaced')

    def test_scan_entries_answer_from_the_index_the_scan_found(self):
        for parent in (self.image, self.image / 'data'):
            with romfs.scandir(parent) as entries:
                for e in entries:
                    st = romfs.stat(e.path)
                    self.assertEqual((e.is_dir(), e.is_file(), e.inode(), e.stat().st_mode, e.stat().st_size, e.stat().st_mtime_ns),
                                     (romfs.isdir(e.path), romfs.isfile(e.path), st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns), e.path)
        with patch.object(romfs, '_resolve', wraps=romfs._resolve) as resolve:   # once per folder walked (and the top), not once more per entry
            walked = list(romfs.walk(self.image))
        self.assertEqual(resolve.call_count, 1 + len(walked))
        self.assertEqual(sorted((Path(d).relative_to(self.image).as_posix(), sorted(ds), sorted(fs)) for d, ds, fs in walked),
                         sorted((Path(d).relative_to(self.src).as_posix(), sorted(ds), sorted(fs)) for d, ds, fs in os.walk(self.src)))
        other = self.root / 'other'; (other / 'only').mkdir(parents=True); romfs_image.pack(other, self.image)   # a new image at the same path: a new scan sees it
        self.assertEqual([e.name for e in romfs.scandir(self.image)], ['only'])

    def test_a_mapping_answers_membership_as_bytes_do(self):   # mmap itself compares a magic with one byte at a time: always false (GitHub issue #3838)
        for path in (self.src / 'data/archive', self.virtual / 'data/archive'):
            with self.subTest(path), romfs.open(path, 'rb') as f, romfs.mmap.mmap(f.fileno(), 0, access=romfs.mmap.ACCESS_READ) as m:
                for at in (0, 4, len(self.data)):   # wherever the mapping was read to
                    m.seek(at)
                    for magic in (b'\x03\x02\x23\x07', b'C\0AB', b'A', b'BNSH', b'CBA'): self.assertEqual(magic in m, magic in self.data, (at, magic))

    def test_seek_read_and_mmap_cannot_cross_an_entry_boundary(self):
        with romfs.open(self.virtual / 'data/archive', 'rb') as f:
            f.seek(-5, 2); self.assertEqual(f.read(100), self.data[-5:])
            f.seek(len(self.data) + 10); self.assertEqual(f.read(), b'')
            with romfs.mmap.mmap(f.fileno(), 0, access=romfs.mmap.ACCESS_READ) as m:
                self.assertEqual(len(m), len(self.data)); self.assertEqual(m[:], self.data)
                self.assertEqual(struct.unpack_from('<I', m)[0], 0x07230203)
                found = re.search(b'ABC', m); assert found is not None; self.assertEqual(found.start(), 4)
                self.assertEqual(hashlib.sha256(m).digest(), hashlib.sha256(self.data).digest())
                self.assertEqual(m.find(b'ABC'), 4); self.assertEqual(m.rfind(b'ABC'), len(self.data) - 4)
                self.assertEqual(m.find(b'archive member'), -1)
        with romfs.open(self.virtual / 'data/zero', 'rb') as f: self.assertEqual(f.read(), b'')
        with romfs.open(self.virtual / 'data/game.zip', 'rb') as f, zipfile.ZipFile(f) as z:
            self.assertEqual(z.read('member'), b'archive member')

    def test_unbuffered_read_clamps_and_avoids_overreading(self):
        sizes = []
        if hasattr(romfs._os, 'pread'):
            real_pread = romfs._os.pread
            def spy_pread(fd, n, off):
                sizes.append(n)
                return real_pread(fd, n, off)
            spy_attr, spy = 'pread', spy_pread
        else:
            real_read = romfs._os.read
            def spy_read(fd, n):
                sizes.append(n)
                return real_read(fd, n)
            spy_attr, spy = 'read', spy_read
        with patch.object(romfs._os, spy_attr, side_effect=spy):
            with romfs.open(self.virtual / 'data/archive', 'rb', buffering=0) as f:
                self.assertEqual(f.read(32), self.data[:32])
                self.assertEqual(f.read(0), b'')
                f.seek(len(self.data) - 6)
                self.assertEqual(f.read(1 << 30), self.data[-6:])
                self.assertEqual(f.read(16), b'')
            with self.assertRaises(ValueError): f.read(1)
            with romfs.open(self.virtual / 'a', 'rb', buffering=0) as f:
                self.assertEqual(f.read(-1), b'prefix!')
                self.assertEqual(f.read(), b'')
        self.assertEqual(sizes, [32, 6, 7])

    def test_binary_contents_are_preserved_across_partial_reads(self):
        # Text-mode reads on Windows translate CRLF and treat 0x1a as EOF.
        data = b'\r\n\x1a\x00\xff' * 1024
        (self.src / 'data/binary').write_bytes(data)
        romfs_image.pack(self.src, self.image)
        o_binary = getattr(os, 'O_BINARY', 0x80000000)
        seen_flags = []
        real_open = romfs._os.open
        def spy_open(path, flags):
            seen_flags.append(flags)
            return real_open(path, flags if hasattr(os, 'O_BINARY') else flags & ~o_binary)
        class _BinaryOS:
            O_BINARY = o_binary
            open = staticmethod(spy_open)
            def __getattr__(self, name): return getattr(os, name)
        with patch.object(romfs, '_os', _BinaryOS()):
            with romfs.open(self.virtual / 'data/binary', 'rb') as f:
                self.assertEqual(f.read(7), data[:7])
                f.seek(5)
                self.assertEqual(f.read(), data[5:])
        self.assertTrue(seen_flags and all(flag & o_binary for flag in seen_flags))

    def test_seek_read_fallback_preserves_independent_cursors_and_both_read_apis(self):
        # Without os.pread, readers must not share a duplicated descriptor's OS cursor, and both read() and readinto() must work.
        read_sizes, dup_calls = [], []
        class _NoPreadOS:
            def __getattr__(self, name):
                if name == 'pread': raise AttributeError(name)
                if name == 'dup':
                    def spy_dup(fd): dup_calls.append(fd); return os.dup(fd)
                    return spy_dup
                if name == 'read':
                    def spy_read(fd, n): read_sizes.append(n); return os.read(fd, n)
                    return spy_read
                return getattr(os, name)
        with patch.object(romfs, '_os', _NoPreadOS()):
            with romfs.reuse_descriptors([self.image]):
                with romfs.open(self.virtual / 'a', 'rb', buffering=0) as a, romfs.open(self.virtual / 'data/archive', 'rb', buffering=0) as b:
                    self.assertNotEqual(a.fileno(), b.fileno())
                    self.assertEqual(a.read(3), b'pre')
                    a_cursor = os.lseek(a.fileno(), 0, os.SEEK_CUR)
                    self.assertEqual(b.read(8), self.data[:8])
                    # Reading b must not disturb a's OS file offset.
                    self.assertEqual(os.lseek(a.fileno(), 0, os.SEEK_CUR), a_cursor)
                    buf = bytearray(4)
                    self.assertEqual(a.readinto(buf), 4)
                    self.assertEqual(bytes(buf), b'fix!')
                    self.assertEqual(a.readinto(buf), 0)
                    b.seek(len(self.data) - 6)
                    self.assertEqual(b.read(1 << 30), self.data[-6:])
                    self.assertEqual(b.read(16), b'')
                with self.assertRaises(ValueError): a.read(1)
                with self.assertRaises(ValueError): a.readinto(bytearray(1))
                with romfs.open(self.virtual / 'data/archive', 'rb') as buffered:
                    self.assertEqual(buffered.read(12), self.data[:12])
                    buffered.seek(-5, 2)
                    self.assertEqual(buffered.read(), self.data[-5:])
                (self.src / 'a').write_bytes(b'replaced')
                romfs_image.pack(self.src, self.image)
                self.assertEqual((self.virtual / 'a').read_bytes(), b'replaced')
        self.assertEqual(dup_calls, [])
        self.assertEqual(read_sizes[:4], [3, 8, 4, 6])

    def test_resolve_normalizes_windows_separators(self):
        real_stat = os.stat(self.image)
        real_img = romfs.Image(self.image)
        def check_prefix(prefix):
            seen_stat, seen_img = [], []
            class _WinPath:
                @staticmethod
                def abspath(p): return p
                def __getattr__(self, name): return getattr(os.path, name)
            class _WinOS:
                sep = '\\'
                path = _WinPath()
                @staticmethod
                def stat(p):
                    seen_stat.append(p)
                    if p == prefix: return real_stat
                    raise FileNotFoundError(p)
                def __getattr__(self, name): return getattr(os, name)
            def fake_image(path, identity):
                seen_img.append(path)
                return real_img if path == prefix else None
            with patch.object(romfs, '_os', _WinOS()), patch.object(romfs, '_image', side_effect=fake_image):
                resolved = romfs._resolve(prefix + r'\data\archive')
            self.assertEqual(resolved, (real_img, 'data/archive'))
            self.assertEqual(seen_stat, [prefix])
            self.assertEqual(seen_img, [prefix])
        for prefix in (r'C:\game\RomFS.img', r'\\?\C:\game\RomFS.img'):
            with self.subTest(prefix=prefix):
                check_prefix(prefix)

    def test_shader_sources_use_portable_labels_for_images_and_dlc(self):
        # Profile shader_groups and output tables use '/' even on Windows.
        with patch.dict(os.environ, DM_GAME='010020D01AD24000'):
            import shader_split
        for tag in ('', 'aoc/0'):
            folder = [label for _, label in shader_split.source_files(str(self.src), tag)]
            image = [label for _, label in shader_split.source_files(str(self.virtual), tag)]
            self.assertEqual(folder, image)
            self.assertIn((tag + '/' if tag else '') + 'data/archive', image)
            self.assertTrue(all('\\' not in label for label in image))
        # Also exercise backslash normalization on POSIX hosts.
        class _WinPath:
            @staticmethod
            def join(*parts): return '\\'.join(parts)
            @staticmethod
            def relpath(p, start): return p[len(start) + 1:]
        class _WinOS:
            sep = '\\'
            path = _WinPath()
            @staticmethod
            def walk(top): yield top + '\\data', [], ['archive']
        with patch.object(shader_split._scan, 'os', _WinOS()):
            self.assertEqual(shader_split.source_files(r'C:\RomFS.img', 'aoc/0'),
                             [(r'C:\RomFS.img\data\archive', 'aoc/0/data/archive')])

    def test_build_scanners_discover_the_same_inputs_from_image_and_folder(self):
        import gl_shaders
        import vk_shaders
        with patch.dict(os.environ, DM_GAME='010020D01AD24000'):
            import shader_split
        self.assertEqual(list(gl_shaders.sources([str(self.virtual)])), list(gl_shaders.sources([str(self.src)])))
        self.assertEqual([Path(p).relative_to(self.virtual) for p in vk_shaders.spirv_files(str(self.virtual))],
                         [Path(p).relative_to(self.src) for p in vk_shaders.spirv_files(str(self.src))])
        jobs, paths = shader_split.zip_jobs([(str(self.virtual / 'data/game.zip'), 'data/game.zip')])
        self.assertEqual(paths, {str(self.virtual / 'data/game.zip')})
        self.assertEqual(jobs[0][2][1], ('member',))
        self.assertEqual(shader_split.scan_file(jobs[0])[1], {})
        # Image replacement must invalidate the process's cached index.
        (self.src / 'new').write_text('new entry'); romfs_image.pack(self.src, self.image)
        self.assertEqual((self.virtual / 'new').read_text(), 'new entry')

    @unittest.skipUnless(shutil.which('zstd'), 'zstd command required')
    def test_zstd_file_inside_an_image(self):
        # Mario Wonder's .zs files are decompressed from the image entry's bytes.
        with patch.dict(os.environ, DM_GAME='010020D01AD24000'):
            import shader_split
        (self.src / 'data/table.byml.zs').write_bytes(subprocess.run(['zstd', '-c', '-q'], input=self.data, capture_output=True, check=True).stdout)
        romfs_image.pack(self.src, self.image)
        self.assertEqual(shader_split.unzs(str(self.virtual / 'data/table.byml.zs')), self.data)

    def test_ipa_packer_keeps_image_as_one_file_and_reuses_it(self):
        out = self.root / 'game.ipa'
        cmd = [sys.executable, str(REPO / 'dm/ios/tools/pack_ipa.py'), str(out), f'Payload/Game.app/romfs.img={self.image}']
        for _ in range(2):
            subprocess.run(cmd, check=True, capture_output=True)
            with zipfile.ZipFile(out) as z:
                self.assertEqual(z.namelist(), ['Payload/', 'Payload/Game.app/', 'Payload/Game.app/romfs.img'])
                self.assertEqual(z.read('Payload/Game.app/romfs.img'), self.image.read_bytes())

    def test_damaged_flag_is_read_on_files_only(self):
        with open(self.image, 'rb') as f: _, ioff, _, _ = romfs_image.HEAD.unpack(f.read(romfs_image.HEAD.size))
        loaded = romfs.Image(self.image); file_k, dir_k = loaded.find('a'), loaded.find('data')
        def flagged(k, flags):
            raw = bytearray(self.image.read_bytes()); raw[ioff + k * romfs.ENT.size + romfs.ENT.size - 1] = flags
            out = self.root / 'flagged.img'; out.write_bytes(raw); return out
        self.assertEqual(romfs.Image(flagged(file_k, 1)).entry(file_k)[5], 1)
        with self.assertRaises(ValueError): romfs.Image(flagged(file_k, 2))
        with self.assertRaises(ValueError): romfs.Image(flagged(dir_k, 1))
        self.assertEqual(romfs_image.read_index(flagged(file_k, 1)), romfs_image.read_index(self.image))


# Reflection fixture for the extractor's damaged paths: a real RomFS (LibHac's builder) behind a real CachedStorage of 4 blocks, as the NCA's hash layers put it, over a storage
# that fails each block holding MAGIC with an integrity result. Prints one line per path: "<path name> <Damaged() exit code> <damaged files, comma-separated>".
DAMAGED_FIXTURE = r'''
using System; using System.Collections.Generic; using System.IO; using System.Reflection;
using LibHac; using LibHac.Fs; using LibHac.Fs.Fsa; using LibHac.FsSystem; using LibHac.Tools.FsSystem; using LibHac.Tools.FsSystem.RomFs; using Path = System.IO.Path;
class Failing : IStorage {
    readonly IStorage b; public Failing(IStorage s) { b = s; }
    public override Result Read(long o, Span<byte> d) { var r = b.Read(o, d); if (r.IsFailure()) return r; return d.IndexOf("HASHFAILED!!"u8) >= 0 ? new Result(2, 4602) : Result.Success; }
    public override Result Write(long o, ReadOnlySpan<byte> s) => b.Write(o, s);
    public override Result Flush() => b.Flush();
    public override Result SetSize(long s) => b.SetSize(s);
    public override Result GetSize(out long s) => b.GetSize(out s);
    public override Result OperateRange(Span<byte> o, OperationId i, long a, long c, ReadOnlySpan<byte> d) => b.OperateRange(o, i, a, c, d);
}
class Fixture {
    const BindingFlags S = BindingFlags.NonPublic | BindingFlags.Static;
    static object F(string n) => typeof(P).GetField(n, S).GetValue(null);
    static void Run(string name, bool allow, string method, params object[] args) {
        var list = (List<string>)F("g_damaged"); list.Clear();
        typeof(P).GetField("g_allow", S).SetValue(null, allow);
        typeof(P).GetMethod(method, S).Invoke(null, args);
        var paths = new List<string>(list); paths.Sort(StringComparer.Ordinal);
        int code = (int)typeof(P).GetMethod("Damaged", S).Invoke(null, null);
        Console.WriteLine($"RESULT {name} {code} {string.Join(",", paths)}");
    }
    static void Main(string[] a) {
        IStorage rom = new RomFsBuilder(new LocalFileSystem(a[0])).Build();
        Func<IFileSystem> open = () => new RomFsFileSystem(new CachedStorage(new Failing(rom), 0x4000, 4, true));
        typeof(P).GetField("g_lenient", S).SetValue(null, (Func<IFileSystem>)(() => new RomFsFileSystem(rom)));
        string o = a[1];
        Run("image-strict", false, "WriteImage", open, Path.Combine(o, "strict.img"));
        Run("image-allow", true, "WriteImage", open, Path.Combine(o, "allow.img"));
        Run("copy-strict", false, "Copy", open, Path.Combine(o, "strict"), null);
        Run("copy-allow", true, "Copy", open, Path.Combine(o, "allow"), null);
        Run("manifest", false, "Manifest", open, Path.Combine(o, "manifest", "romfs_manifest.tsv"));
    }
}
'''


@unittest.skipUnless(shutil.which('dotnet'), '.NET SDK required')
class ExtractImage(unittest.TestCase):
    def test_every_damaged_file_is_listed_past_the_hash_cache(self):
        # 8 damaged files use up CachedStorage's 4 blocks: a filesystem kept after its failures throws "The LinkedList is empty" and no list comes out (issue #810).
        # MAGIC sits in the middle of a 64 KB file, so the 16 KB block that fails holds only that file; .nro makes the manifest read the whole file.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); src = root / 'files'; src.mkdir(); out = root / 'out'; out.mkdir()
            bad, good = {}, {}
            for i in range(8):
                body = bytearray(bytes([0x40 + i]) * 0x10000); body[0x8000:0x800c] = b'HASHFAILED!!'
                bad[f'bad{i}.nro'] = bytes(body); good[f'good{i}'] = bytes([0x60 + i]) * 0x10000
            for name, data in {**bad, **good}.items(): (src / name).write_bytes(data)
            project = root / 'fixture.csproj'
            project.write_text('<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework>'
                               '<StartupObject>Fixture</StartupObject><AllowUnsafeBlocks>true</AllowUnsafeBlocks></PropertyGroup><ItemGroup>'
                               f'<Compile Include="{REPO}/dm/tools/nx_extract/Program.cs" Link="Extractor.cs" />'
                               '<PackageReference Include="LibHac" Version="0.19.0" /></ItemGroup></Project>')
            (root / 'Fixture.cs').write_text(DAMAGED_FIXTURE)
            result = subprocess.run(['dotnet', 'run', '--project', str(project), '--', str(src), str(out)], capture_output=True, text=True, timeout=240)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            rows = {r[1]: r[2:] for r in (line.split(' ') for line in result.stdout.splitlines() if line.startswith('RESULT '))}
            listed = ','.join(f'/{name}' for name in sorted(bad))
            self.assertEqual(rows, {'image-strict': ['3', listed], 'image-allow': ['0', listed], 'copy-strict': ['3', listed], 'copy-allow': ['0', listed], 'manifest': ['3', listed]})
            self.assertEqual(result.stdout.count('[RED] hash check failed: /bad0.nro'), 5)   # the list itself, on each of the five paths

            self.assertFalse((out / 'strict.img').exists()); self.assertFalse(Path(str(out / 'strict.img') + '.part').exists())
            image = romfs.Image(out / 'allow.img'); virtual = romfs.Path(out / 'allow.img')
            for name, data in {**bad, **good}.items():
                self.assertEqual((virtual / name).read_bytes(), data, name)
                self.assertEqual(image.entry(image.find(name))[5], 1 if name in bad else 0, name)

            self.assertEqual(sorted(p.name for p in (out / 'strict').iterdir()), sorted(good))
            self.assertEqual({p.name: p.read_bytes() for p in (out / 'allow').iterdir()}, {**bad, **good})
            self.assertEqual(len((out / 'manifest/romfs_manifest.tsv').read_text().splitlines()), 17)   # its header and each file, damaged ones too


    def test_extractor_streams_populated_and_empty_filesystems(self):
        # Exercise the actual LibHac writer without an NSP or keys, including empty
        # directories and a file larger than its streaming buffer.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); src = root / 'files'; (src / 'data/empty').mkdir(parents=True)
            data = b'\x00\x01\x02\xff' * (2 << 20)
            (src / 'data/large').write_bytes(data); (src / 'zero').touch()
            (src / 'sample').write_bytes(b'archived DLC')
            project = root / 'fixture.csproj'
            project.write_text('<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework>'
                               '<StartupObject>Fixture</StartupObject><AllowUnsafeBlocks>true</AllowUnsafeBlocks></PropertyGroup><ItemGroup>'
                               f'<Compile Include="{REPO}/dm/tools/nx_extract/Program.cs" Link="Extractor.cs" />'
                               '<PackageReference Include="LibHac" Version="0.19.0" /></ItemGroup></Project>')
            (root / 'Fixture.cs').write_text('using System; using System.Reflection; using LibHac.Common; using LibHac.Fs; using LibHac.Fs.Fsa; '
                'using LibHac.FsSystem; using LibHac.Tools.Fs; using LibHac.Tools.FsSystem.RomFs; class Fixture { static void Main(string[] a) {'
                'var write = typeof(P).GetMethod("WriteImage", BindingFlags.NonPublic | BindingFlags.Static);'
                'using var fs = new LocalFileSystem(a[0]); write.Invoke(null, new object[]{(Func<IFileSystem>)(() => fs), a[1]});'
                'write.Invoke(null, new object[]{null, a[2]});'
                'using var file = new UniqueRef<IFile>(); fs.OpenFile(ref file.Ref, "/sample".ToU8Span(), OpenMode.Read).ThrowIfFailure();'
                'var builder = new RomFsBuilder(); builder.AddFile("/D:/sample", file.Get);'
                'using var archive = new RomFsFileSystem(builder.Build());'
                'write.Invoke(null, new object[]{(Func<IFileSystem>)(() => archive), a[3]}); }}')
            image, empty, dlc = root / 'RomFS.img', root / 'empty.img', root / 'dlc.img'
            result = subprocess.run(['dotnet', 'run', '--project', str(project), '--', str(src), str(image), str(empty), str(dlc)], capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            shutil.rmtree(src)
            virtual = romfs.Path(image)
            loaded = romfs.Image(image); self.assertEqual({loaded.entry(k)[5] for k in range(loaded.count)}, {0})   # no flag without a failed file: a clean image's identity stays as it was
            self.assertEqual((virtual / 'data/large').read_bytes(), data)
            self.assertTrue((virtual / 'data/empty').is_dir()); self.assertEqual((virtual / 'zero').read_bytes(), b'')
            self.assertEqual(list(romfs.Path(empty).iterdir()), [])
            self.assertEqual((romfs.Path(dlc) / 'D:/sample').read_bytes(), b'archived DLC')
            self.assertFalse((root / 'RomFS').exists()); self.assertFalse(Path(str(image) + '.part').exists())


if __name__ == '__main__': unittest.main()
