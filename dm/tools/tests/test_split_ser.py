"""Bounded SER resource selection for the NVN splitter (id Tech 6, DOOM 2016): the newest index of a family decides each resource's copy, and only its renderProg generated/nx/*.sb members are read."""
import contextlib
import io
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from dm.tools.tests.test_split_gzip import fz, ss
import profile_guess
import romfs_image
import ser

REPO = Path(__file__).resolve().parents[3]
NEWEST = (2, 3, 4, 5)   # the tags of the pairs the newest copy of each shader holds; 1 is the replaced copy
SOURCES = {'/gameresources.patch#generated/nx/one.sb#GLSLC@0x0#var', '/gameresources.patch#generated/nx/three.sb#GLSLC@0x0#var',
           '/gameresources.resources#generated/nx/two.sb#GLSLC@0x0#var', '/gameresources_002.patch#generated/nx/four.sb#GLSLC@0x0#var'}


def string(s):
    return struct.pack('<I', len(s)) + s


def deflate(data):
    """A raw Deflate stream as a compressed member is stored: flushed, without Deflate's end-of-stream marker, so that zlib's eof stays unset after the whole of it"""
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush(zlib.Z_SYNC_FLUSH)


def program(payload):
    """A shader member: the 8-byte header (a checksum the split does not read, the payload length minus 8) and its GLSLC output"""
    return struct.pack('>II', 0, len(payload)) + payload


def pair(tag):
    """A vertex / pixel pair whose code areas end in tag, so that each pair has its own keys"""
    return [(ctl, code[:-8] + tag.to_bytes(8, 'little')) for ctl, code in (fz.VS, fz.PS)]


def keys_of(tag):
    """(vertex key, pixel key) of pair(tag)"""
    return tuple(ss.skey(ctl, code) for ctl, code in pair(tag))


def index(*rows):
    """An index file: one entry per resource {type, name, file, offset, size, stored size, container number}, in order"""
    body = b''.join(struct.pack('>I', i) + string(r['type']) + string(r['name']) + string(r['file']) + struct.pack('>QIIIB', r['offset'], r['size'], r['stored'], 0, r['number'])
                    for i, r in enumerate(rows))
    return ser.MAGIC + struct.pack('>I', ser.HEADER_SIZE + len(body) - 0x20) + bytes(24) + struct.pack('>I', len(rows)) + body


def index_list(*pairs):
    """master.index: a u32 count and that many pairs of strings, naming other index files"""
    return ser.MAGIC + struct.pack('>I', len(pairs)) + b''.join(string(a) + string(b) for a, b in pairs)


def container(*members):
    """A container file: the 16-byte header, then the members one after another → (its bytes, each member's (offset, stored size))"""
    d, where = bytearray(ser.MAGIC + bytes(12)), []
    for member in members:
        where.append((len(d), len(member))); d += member
    return bytes(d), where


class Ser(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'RomFS' / 'base'

    def build(self, **changes):
        """The gameresources family. Generation 0 (gameresources.index) lists two shaders in gameresources.resources (one stored, one compressed) beside files that only look like shaders: an image,
        another renderProg, a file of another type under the shaders' folder, a renderProg whose file is not .sb and an empty one; generation 1 (gameresources.pindex) moves the first shader to
        gameresources.patch, compressed, and adds a stored one there and a compressed one that generation 2 no longer lists; generation 2 (gameresources_002.pindex) adds one in gameresources_002.patch.
        changes replace fields of an index row: s1, s1_new, s2, s3, s_gone, s4, image, renderprog, other, text, empty"""
        shutil.rmtree(self.root, ignore_errors=True); self.root.mkdir(parents=True)
        self.old, self.new, self.kept, self.added, self.gone, self.last = (program(fz.glslc(pair(tag))) for tag in (1, 2, 3, 4, 6, 5))
        junk = b'\xde\xad' * 512   # an image, another renderProg and files that only look like shaders: no GLSLC output, so the split would report reading one
        files = {'gameresources.resources': (self.old, deflate(self.kept), junk, junk, junk, junk), 'gameresources.patch': (deflate(self.new), self.added, deflate(self.gone)), 'gameresources_002.patch': (deflate(self.last),)}
        w = {}
        for name, members in files.items():
            data, w[name] = container(*members); (self.root / name).write_bytes(data)
        c0, c1, c2 = (w[n] for n in ('gameresources.resources', 'gameresources.patch', 'gameresources_002.patch'))
        self.rows = dict(
            s1=dict(type=b'renderProg', name=b'one', file=b'generated/nx/one.sb', offset=c0[0][0], size=len(self.old), stored=c0[0][1], number=0),
            s1_new=dict(type=b'renderProg', name=b'one', file=b'generated/nx/one.sb', offset=c1[0][0], size=len(self.new), stored=c1[0][1], number=1),
            s2=dict(type=b'renderProg', name=b'two', file=b'generated/nx/two.sb', offset=c0[1][0], size=len(self.kept), stored=c0[1][1], number=0),
            s3=dict(type=b'renderProg', name=b'three', file=b'generated/nx/three.sb', offset=c1[1][0], size=len(self.added), stored=c1[1][1], number=1),
            s_gone=dict(type=b'renderProg', name=b'gone', file=b'generated/nx/gone.sb', offset=c1[2][0], size=len(self.gone), stored=c1[2][1], number=1),
            s4=dict(type=b'renderProg', name=b'four', file=b'generated/nx/four.sb', offset=c2[0][0], size=len(self.last), stored=c2[0][1], number=2),
            image=dict(type=b'image', name=b'splash', file=b'textures/splash.bcr', offset=c0[2][0], size=len(junk), stored=len(junk), number=0),
            renderprog=dict(type=b'renderProg', name=b'ambient', file=b'generated/renderprogs/ambient_nx.bin', offset=c0[3][0], size=len(junk), stored=len(junk), number=0),
            other=dict(type=b'image', name=b'five', file=b'generated/nx/five.sb', offset=c0[4][0], size=len(junk), stored=len(junk), number=0),
            text=dict(type=b'renderProg', name=b'notes', file=b'generated/nx/notes.txt', offset=c0[5][0], size=len(junk), stored=len(junk), number=0),
            empty=dict(type=b'renderProg', name=b'none', file=b'generated/nx/none.sb', offset=1 << 30, size=0, stored=0, number=7))   # empty: left out, wherever it says it lies
        for name, fields in changes.items(): self.rows[name].update(fields)
        r = self.rows
        others = (r['image'], r['renderprog'], r['other'], r['text'], r['empty'])
        (self.root / 'gameresources.index').write_bytes(index(r['s2'], r['s1'], *others))   # gameresources.resources is met before gameresources.patch
        (self.root / 'gameresources.pindex').write_bytes(index(r['s2'], r['s1_new'], *others, r['s3'], r['s_gone']))
        (self.root / 'gameresources_002.pindex').write_bytes(index(r['s2'], r['s1_new'], *others, r['s3'], r['s4']))
        (self.root / 'master.index').write_bytes(index_list((b'gameresources.index', b'gameresources'), (b'gameresources.pindex', b'gameresources')))

    def plan(self, root=None):
        """The splitter's plan of a folder or an image-backed family: (the jobs, the files left to the loose scan)"""
        files = ss.source_files(root or self.root)
        heads = dict(zip((p for p, _ in files), ss.file_heads([p for p, _ in files])))
        return ss.plan_jobs(files, heads, [str(root or self.root)], [])

    def scan(self, plan):
        """The keys, the pairs and the extras of every job, with what the split printed"""
        keys, pairs, extras, out = {}, set(), [], io.StringIO()
        with contextlib.redirect_stdout(out):
            for job in plan:
                _, found, paired, extra = ss.scan_file(job); keys.update(found); pairs |= paired; extras.append(extra)
        return keys, pairs, extras, out.getvalue()

    def test_split_reads_the_newest_copy_of_each_shader_member(self):
        self.build()
        plan, loose = self.plan()
        self.assertEqual(loose, [])   # no SER file goes to the loose scan: the containers are read member by member
        self.assertEqual([(rel, [m[0] for m in args[1]]) for _, rel, args in plan],
                         [('gameresources.patch', ['generated/nx/one.sb']), ('gameresources.patch', ['generated/nx/three.sb']), ('gameresources.resources', ['generated/nx/two.sb']), ('gameresources_002.patch', ['generated/nx/four.sb'])])
        keys, pairs, extras, out = self.scan(plan)
        self.assertEqual((extras, out), ([{}] * 4, ''))   # the replaced copy, the empty shader and the files that only look like shaders are never read
        self.assertEqual(set(keys), {k for tag in NEWEST for k in keys_of(tag)})
        self.assertEqual(pairs, {keys_of(tag) for tag in NEWEST})
        self.assertEqual({v[0] for v in keys.values()}, SOURCES)

    def test_one_job_per_container_holds_the_members_in_the_newest_indexes_order(self):
        self.build()
        s1, s3 = self.rows['s1_new'], self.rows['s3']
        jobs = ss.ser_jobs(ss.source_files(self.root), parts=1)
        self.assertEqual([(rel, [m[0] for m in args[1]]) for _, rel, args in jobs],
                         [('gameresources.patch', ['generated/nx/one.sb', 'generated/nx/three.sb']), ('gameresources.resources', ['generated/nx/two.sb']), ('gameresources_002.patch', ['generated/nx/four.sb'])])
        self.assertEqual(jobs[0][2], (ser.MAGIC, [('generated/nx/one.sb', s1['offset'], s1['stored'], s1['size']), ('generated/nx/three.sb', s3['offset'], s3['stored'], s3['size'])]))

    def test_packed_romfs_image_reads_what_the_folder_does(self):
        self.build()
        image = self.root.with_suffix('.img'); romfs_image.pack(self.root, image)
        for root in (self.root, image):
            with self.subTest(root=root.name):
                plan, loose = self.plan(root)
                self.assertEqual(loose, [])
                keys, pairs, extras, out = self.scan(plan)
                self.assertEqual((extras, out), ([{}] * 4, ''))
                self.assertEqual((set(keys), pairs, {v[0] for v in keys.values()}), ({k for tag in NEWEST for k in keys_of(tag)}, {keys_of(tag) for tag in NEWEST}, SOURCES))

    def test_stored_and_compressed_members_read_the_same(self):
        self.build()
        raw = program(fz.glslc(pair(7)))
        data, [(stored, n), (packed, m)] = container(raw, deflate(raw))
        path = self.root / 'x.patch'; path.write_bytes(data)
        self.assertEqual((n, m < n), (len(raw), True))
        found = ss.ser_shaders(path, 'x.patch', [('a.sb', stored, n, len(raw)), ('b.sb', packed, m, len(raw))])
        self.assertEqual([f[0] for f in found], ['/x.patch#a.sb#GLSLC@0x0#var'] * 2 + ['/x.patch#b.sb#GLSLC@0x0#var'] * 2)
        self.assertEqual({ss.skey(ctl, code) for _, _, ctl, code in found}, set(keys_of(7)))

    def test_shader_listed_only_by_an_older_generation_is_not_read(self):
        """The newest index of a family is the game's list: a resource only an earlier generation lists is gone, and its bytes are never read"""
        self.build()
        gone = self.rows['s_gone']
        path = self.root / 'gameresources.patch'; d = bytearray(path.read_bytes())
        o, n = int(gone['offset']), int(gone['stored']); d[o:o + n] = bytes(n)   # were it read, it would be reported
        path.write_bytes(d)
        plan, loose = self.plan()
        self.assertNotIn('generated/nx/gone.sb', [m[0] for _, _, args in plan for m in args[1]])
        keys, pairs, extras, out = self.scan(plan)
        self.assertEqual((extras, out), ([{}] * 4, ''))
        self.assertEqual((set(keys_of(4)) <= set(keys), set(keys_of(6)) & set(keys)), (True, set()))

    def test_damage_is_reported_by_its_index(self):
        pindex, last = self.root / 'gameresources.pindex', self.root / 'gameresources_002.pindex'
        def leftover():   # the newest index counts one entry fewer than it holds: the last is left over after them
            whole = bytearray(last.read_bytes()); struct.pack_into('>I', whole, 0x20, 7); last.write_bytes(whole)
        def missing(): (self.root / 'gameresources_002.patch').unlink()
        def truncated(): last.write_bytes(last.read_bytes()[:-5])
        for name, prepare, damaged, error in (
                ('missing container', missing, 'gameresources_002.pindex', 'shader generated/nx/four.sb names container gameresources_002.patch, which is not among the files'),
                ('truncated newest index', truncated, 'gameresources_002.pindex', 'runs past the end of the index'),
                ('entries not ending at the end', leftover, 'gameresources_002.pindex', 'the entries end at'),
                ('range outside its container', lambda: self.build(s2=dict(offset=1 << 20)), 'gameresources_002.pindex', 'shader generated/nx/two.sb: payload lies outside gameresources.resources'),
                ('oversized member', lambda: self.build(s3=dict(size=ser.MAX_MEMBER + 1)), 'gameresources_002.pindex', 'shader generated/nx/three.sb: payload exceeds 64 MiB limit')):
            with self.subTest(name):
                self.build(); prepare()
                plan, loose = self.plan()
                self.assertEqual(loose, [])   # the indexes and the containers stay out of the loose scan
                self.assertEqual([(rel, args[1]) for _, rel, args in plan], [(damaged, None)])
                keys, pairs, extras, out = self.scan(plan)
                self.assertEqual((keys, pairs), ({}, set()))
                self.assertEqual([extra[:1] + extra[2:] for extra in extras], [('unreadable', 1)])   # one file left out: the index, whose rel the job carries
                self.assertIn(error, extras[0][1]); self.assertIn(str(self.root / damaged), extras[0][1])
                self.assertTrue(out.startswith(f'[RED] {damaged}: ') and out.endswith('(its shaders are left out)\n'))
        # an earlier generation is not read once the newest index stands: its damage is not this split's to report
        self.build(); pindex.write_bytes(pindex.read_bytes()[:-5])
        keys, pairs, extras, out = self.scan(self.plan()[0])
        self.assertEqual((extras, out), ([{}] * 4, ''))

    def test_damaged_members_are_reported_and_the_others_read(self):
        self.build(s3=dict(size=4, stored=4))   # the stored shader is cut to its checksum: shorter than the 8-byte program header
        s1 = self.rows['s1_new']
        path = self.root / 'gameresources.patch'; d = bytearray(path.read_bytes())
        o, n = int(s1['offset']), int(s1['stored']); d[o:o + n] = bytes(n)   # a Deflate stream that is none: a stored block whose lengths disagree
        path.write_bytes(d)
        keys, pairs, extras, out = self.scan(self.plan()[0])
        self.assertEqual([extra if isinstance(extra, dict) else extra[0] for extra in extras], ['unreadable', 'unreadable', {}, {}])
        self.assertIn('/gameresources.patch#generated/nx/one.sb: invalid Deflate stream', extras[0][1])
        self.assertIn('/gameresources.patch#generated/nx/three.sb: truncated program header', extras[1][1])
        self.assertEqual((set(keys), pairs), ({k for tag in (3, 5) for k in keys_of(tag)}, {keys_of(3), keys_of(5)}))
        self.assertEqual(out.count('[RED]'), 2)

    def test_member_damage_is_named(self):
        self.build()
        raw = program(fz.glslc(pair(7))); packed = deflate(raw); cut = len(packed) // 2
        for name, data, stored, size, error in (
                ('program header size', raw[:4] + struct.pack('>I', 1) + raw[8:], len(raw), len(raw), 'program header size does not match the member'),
                ('Deflate stream cut short', packed[:cut], cut, len(raw), f'the Deflate stream does not inflate to the {len(raw)} bytes the index says'),
                ('Deflate stream longer than the index says', deflate(raw + bytes(64)), len(deflate(raw + bytes(64))), len(raw), f'the Deflate stream does not inflate to the {len(raw)} bytes the index says'),
                ('stream shorter than the index says', packed, len(packed) + 4, len(raw), 'truncated shader member')):
            with self.subTest(name):
                path = self.root / 'x.patch'; path.write_bytes(ser.MAGIC + bytes(12) + data)
                with self.assertRaisesRegex(SystemExit, f'^\\[RED\\] /x.patch#generated/nx/a.sb: {error}'): ss.ser_shaders(path, 'x.patch', [('generated/nx/a.sb', 16, stored, size)])

    def test_index_list_and_empty_index_yield_nothing(self):
        self.build()
        master = self.root / 'master.index'
        self.assertEqual(ser.entries(master), [])
        self.assertEqual(ss.ser_jobs([(str(master), 'master.index')]), [])
        (self.root / 'gameresources.index').write_bytes(index())   # an index without entries
        self.assertEqual(ser.entries(self.root / 'gameresources.index'), [])
        plan, loose = self.plan()
        self.assertEqual((loose, [rel for _, rel, args in plan if args[1] is None or 'index' in rel]), ([], []))
        for data in (master.read_bytes()[:-3], ser.MAGIC + bytes(3)):   # an index list cut short, and a header cut short: damaged indexes, not lists
            master.write_bytes(data)
            with self.assertRaisesRegex(ValueError, f'{master}: '): ser.entries(master)

    def test_entries_and_generations(self):
        self.build()
        r = self.rows
        def row(s): return tuple(bytes(r[s][k]).decode() for k in ('type', 'name', 'file')) + tuple(int(r[s][k]) for k in ('offset', 'size', 'stored', 'number'))
        self.assertEqual([ser.family(self.root / n) for n in ('gameresources.index', 'gameresources.pindex', 'gameresources_002.pindex', 'master.index')],
                         [('gameresources', 0), ('gameresources', 1), ('gameresources', 2), ('master', 0)])
        pindex = self.root / 'gameresources.pindex'; whole = bytearray(pindex.read_bytes())
        struct.pack_into('>I', whole, 4, 0); pindex.write_bytes(whole)   # the u32 at +4 is not required to be anything
        self.assertEqual(ser.entries(pindex), [row(s) for s in ('s2', 's1_new', 'image', 'renderprog', 'other', 'text', 'empty', 's3', 's_gone')])

    def test_survey_counts_ser_files(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); (root / 'main').write_bytes(b'NSO0')
            manifest = root / 'romfs_manifest.tsv'
            manifest.write_text(f'/base/gameresources.patch\t123\t{(ser.MAGIC + bytes(28)).hex()}\n/base/other.bin\t4\t{b"junk".hex()}\n')
            with mock.patch.object(profile_guess, 'nso', return_value=(b'', '', [0, 0, 0], 0)), mock.patch.object(profile_guess.nso_syms, 'dynsyms', return_value=[]):
                rom = profile_guess.facts_of(root, manifest)['romfs']
            self.assertEqual(dict(rom['mags']), {'id Tech SER': 1})

    def test_cli_splits_a_packed_image(self):
        self.build()
        root = self.root.parent
        image = self.root.with_suffix('.img'); romfs_image.pack(self.root, image)
        main = root / 'main'; main.write_bytes(b'NSO0' + bytes(0xfc))
        out = [root / n for n in ('pkg', 'map.tsv', 'facts.tsv', 'pairs.tsv', 'pso.tsv')]
        r = subprocess.run([sys.executable, REPO / 'dm/gfx/tools/shader_split.py', image, main, *out], capture_output=True, text=True,
                           env=dict(os.environ, DM_GAME='0100C1F0051B6000', J='2'))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr); self.assertNotIn('[RED]', r.stdout + r.stderr)
        self.assertIn('shaders: 8 (', r.stdout)
        self.assertEqual({row[4] for row in (line.split('\t') for line in out[1].read_text().splitlines()) if row[0].endswith('.bin')}, SOURCES)


if __name__ == '__main__': unittest.main()
