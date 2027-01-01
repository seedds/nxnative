#!/usr/bin/env python3
# The compile cache as one file (dm/tools/shader_cache.py): entries in and out, bytes stored once, several threads and processes, a damaged file, pruning, and taking in a cache from before it.
import concurrent.futures as cf, contextlib, errno, hashlib, os, sqlite3, subprocess, sys, tarfile, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import shader_cache

D1, D2, D3 = 'a' * 64, 'b' * 64, 'c' * 64
APPLE_PYTHON = '/usr/bin/python3'   # Xcode's, whose sqlite3 is Apple's /usr/lib/libsqlite3.dylib: a fork that opens a database there dies (GitHub issue #2354)
SERVED = STORE = None   # what the forked workers inherit, and each worker's own store


def worker_start():
    global STORE
    assert SERVED is not None; STORE = SERVED.worker()


def forked_work(i):
    s = STORE; assert s is not None
    for j in range(300): s.put(f'f{i}/{j}', f'{i}'.encode() * 1000); assert s.get(f'f{i}/{j}') == f'{i}'.encode() * 1000
    with s.batch():
        with s.batch(): s.put(f'f{i}/batch', b'b')
        assert s.has(f'f{i}/batch')
    try:
        with s.batch(): s.put(f'f{i}/undone', b'u'); raise KeyError(i)
    except KeyError: pass
    try: s._call('close')
    except ValueError: pass
    else: raise AssertionError('a worker closed the store')
    tmp = f'{WORK}/{i}'
    assert s.to_file(f'f{i}/0', tmp) and not s.to_file('none', tmp); s.put_file(f'f{i}/file', tmp)
    return s.get('before'), sorted(s.names(f'f{i}/'))[-2:], s.get(f'f{i}/file'), s.full


def dies_in_batch(i):
    s = STORE; assert s is not None
    with s.batch(): s.put('dead', b'd'); os._exit(9)


def remote_blob_ids(prefix):
    assert STORE is not None
    return STORE.blob_ids(prefix)


def forked_stores(path, work):
    """Four forked workers of a process that has opened the store, as dmsh_build.py makes them → their results, and what the store holds then"""
    import multiprocessing
    global SERVED, WORK
    WORK = work; store = shader_cache.Store(path); store.put('before', b'0'); SERVED = shader_cache.Served(store, 4)
    with multiprocessing.get_context('fork').Pool(4, initializer=worker_start) as pool:   # every worker forked here, on any Python (an executor of Python 3.9 forks them as work comes)
        SERVED.start()
        got = pool.map(forked_work, range(4), 1)
    store.put('after', b'1')   # this process's connection still works
    return got, len(store.names('f')), store.has('f0/undone'), store.get('after')


WORK = ''
EXPECT = ([(b'0', [f'f{i}/batch', f'f{i}/file'], f'{i}'.encode() * 1000, False) for i in range(4)], 1208, False, b'1')


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root = Path(t.name); self.path = self.root / 'cas.db'; self.said = []
        self.store = shader_cache.Store(self.path, self.said.append); self.addCleanup(self.store.close)

    def blobs(self): return self.store.db.execute('SELECT count(*) FROM blob').fetchone()[0]


@unittest.skipIf(sys.version_info < (3, 11), 'an sqlite3 error carries its code from Python 3.11')
class Renumbered(unittest.TestCase):
    """A new file that takes another inode at its first write (an exFAT drive under macOS 26.6.2, GitHub issue #2434): SQLite's real SQLITE_READONLY_DBMOVED, made here by
    putting a copy of the file in its place. DM_EXFAT_DIR=<a folder on an exFAT volume> also runs test_on_the_drive there"""
    def setUp(self):
        t = tempfile.TemporaryDirectory(dir=os.environ.get('DM_EXFAT_DIR')); self.addCleanup(t.cleanup)
        self.path = Path(t.name) / 'sub' / 'cas.db'
        self.renumber = 0; self.opened = 0; connect = shader_cache.sqlite3.connect; test = self

        class Drive(sqlite3.Connection):
            def execute(self, sql, *args):
                cursor = super().execute(sql, *args)
                if sql.startswith('PRAGMA auto_vacuum') and test.renumber:
                    test.renumber -= 1; copy = test.path.with_name('copy'); copy.write_bytes(test.path.read_bytes()); os.replace(copy, test.path)
                return cursor

        def counted(*a, **k): self.opened += 1; return connect(*a, factory=Drive, **k)
        patcher = mock.patch.object(shader_cache.sqlite3, 'connect', counted); patcher.start(); self.addCleanup(patcher.stop)

    def check(self, opened):
        s = shader_cache.Store(self.path); self.addCleanup(s.close)
        if opened: self.assertEqual(self.opened, opened)
        for i in range(200): s.put(f'x/{i}', os.urandom(5000))
        self.assertEqual(len(s.names('x/')), 200)
        self.assertEqual([s.db.execute(f'PRAGMA {p}').fetchone()[0] for p in ('page_size', 'auto_vacuum', 'journal_mode')], [16384, 2, 'wal'])

    def test_a_renumbered_file_is_opened_again(self): self.renumber = 1; self.check(2)

    def test_a_file_that_moves_again_fails(self):
        self.renumber = 2
        with self.assertRaises(sqlite3.OperationalError) as e: shader_cache.Store(self.path)
        self.assertEqual((e.exception.sqlite_errorcode, self.opened), (shader_cache.DBMOVED, 2))

    def test_on_the_drive(self): self.check(0 if os.environ.get('DM_EXFAT_DIR') else 1)   # opened once where the file keeps the inode SQLite notes, as on APFS; twice on such a drive


class Entries(Base):
    def test_in_and_out(self):
        self.store.put('x/y', b'bytes')
        self.assertEqual(self.store.get('x/y'), b'bytes'); self.assertTrue(self.store.has('x/y'))
        self.assertIsNone(self.store.get('absent')); self.assertFalse(self.store.has('absent'))
        self.store.put('x/y', b'new'); self.assertEqual(self.store.get('x/y'), b'new')

    def test_empty_entry(self):
        self.store.put('e', b''); self.assertEqual(self.store.get('e'), b''); self.assertTrue(self.store.has('e'))
        out = self.root / 'out'; self.assertTrue(self.store.to_file('e', out)); self.assertEqual(out.read_bytes(), b'')

    def test_names_take_a_prefix_only(self):
        for n in ('shader/a/mac/x', 'shader/a/ios/x', 'shader/ab/mac/x', 'shader0'): self.store.put(n, b'1')
        self.assertEqual(self.store.names('shader/a/'), {'shader/a/mac/x', 'shader/a/ios/x'})

    def test_delete_prefix_takes_only_its_names_and_bytes_shared_stay(self):   # dmsh_build.py's staged outputs, once its image is written
        self.store.put('stage/x/mac/k_b.metallib', b'shared'); self.store.put('stage/x/mac/k_b.json', b'staged only')
        self.store.put('shader/d/mac/k_b.metallib', b'shared'); self.store.put('stage/xy', b'another stage')
        self.store.delete_prefix('stage/x/')
        self.assertEqual(self.store.names('stage/'), {'stage/xy'})
        self.assertEqual(self.store.get('shader/d/mac/k_b.metallib'), b'shared')
        self.assertEqual(self.blobs(), 2)   # 'staged only' gave its bytes back; 'shared' is still named

    def test_the_same_bytes_are_stored_once(self):   # a library under its MSL's digest and its shader's digest was one APFS clone
        self.store.put('metallib/mac/d.metallib', b'L' * 100000); self.store.put('shader/d/mac/k_b.metallib', b'L' * 100000)
        self.assertEqual(self.blobs(), 1)
        self.assertEqual(self.store.get('shader/d/mac/k_b.metallib'), b'L' * 100000)

    def test_blob_ids_match_shared_local_entries_only(self):
        ro_path = self.root / 'ro.db'
        ro = shader_cache.Store(ro_path); ro.put('stage/a/ro', b'same'); ro.close()
        s = shader_cache.Store(self.root / 'local.db', readonly=ro_path); self.addCleanup(s.close)
        s.put('stage/a/1', b'same'); s.put('stage/a/2', b'same'); s.put('stage/a/3', b'other'); s.put('stage/ab/1', b'same')
        ids = s.blob_ids('stage/a/')
        self.assertEqual(set(ids), {'stage/a/1', 'stage/a/2', 'stage/a/3'})
        self.assertEqual(ids['stage/a/1'], ids['stage/a/2'])
        self.assertNotEqual(ids['stage/a/1'], ids['stage/a/3'])

    def test_to_file_and_from_file(self):
        src, dst = self.root / 'src', self.root / 'dst'; src.write_bytes(b'data')
        self.store.put_file('f', src)
        self.assertTrue(self.store.to_file('f', dst)); self.assertEqual(dst.read_bytes(), b'data')
        self.assertFalse(self.store.to_file('absent', self.root / 'none')); self.assertFalse((self.root / 'none').exists())

    def test_to_file_removes_tmp_after_failed_write_or_rename(self):
        dst = self.root / 'dst'; dst.write_bytes(b'old')
        self.store.put('f', b'new data')
        @contextlib.contextmanager
        def failing_open(path, mode):
            with open(path, mode) as file:
                def write(data):
                    file.write(data[:2])
                    raise OSError(errno.ENOSPC, 'No space left on device')
                yield mock.Mock(write=write)
        for action in ('write', 'rename'):
            with self.subTest(action=action):
                patch = mock.patch.object(shader_cache, 'open', failing_open, create=True) if action == 'write' else mock.patch.object(shader_cache.os, 'replace', side_effect=OSError(errno.ENOSPC, 'No space left on device'))
                with patch:
                    with self.assertRaises(OSError) as raised: self.store.to_file('f', dst)
                self.assertEqual(raised.exception.errno, errno.ENOSPC)
                self.assertEqual(dst.read_bytes(), b'old')
                self.assertEqual(list(self.root.glob('dst.tmp-*')), [])

    def test_other_threads_read_on_connections_of_their_own(self):
        # one connection gives an entry's bytes at 190 MB/s; the library image is written from 300,000 entries (shader_lib.py write), read by a few threads at once
        for i in range(50): self.store.put(f's/{i}', bytes([i]) * 40000)
        self.assertEqual(self.store.get('s/7'), bytes([7]) * 40000); self.assertEqual(self.store.readers, {})   # the thread that opened it: the one connection, as before
        with cf.ThreadPoolExecutor(4) as pool: got = list(pool.map(lambda i: self.store.get(f's/{i}'), range(50)))
        self.assertEqual(got, [bytes([i]) * 40000 for i in range(50)])
        self.assertTrue(0 < len(self.store.readers) <= 4)
        self.store.put('s/new', b'written since'); self.store.delete_prefix('s/1')   # what was written since is read, what was removed is gone
        with cf.ThreadPoolExecutor(1) as pool: self.assertEqual(pool.submit(lambda: [self.store.get(n) for n in ('s/new', 's/1', 's/2', 'absent')]).result(), [b'written since', None, bytes([2]) * 40000, None])
        self.store.close()
        self.assertEqual(os.listdir(self.root), ['cas.db']); self.assertEqual(self.store.readers, {})   # their connections closed with it: one file is left

    def test_a_read_in_another_thread_waits_for_a_batch_and_a_batch_reads_what_it_wrote(self):
        started, reading, read, releasing = threading.Event(), threading.Event(), [], []
        def reader(): started.wait(20); reading.set(); read.append((self.store.get('in/batch'), time.monotonic()))
        def writer():
            with self.store.batch():
                self.store.put('in/batch', b'whole'); self.assertEqual(self.store.get('in/batch'), b'whole')   # its own write, on the one connection
                started.set(); reading.wait(20); time.sleep(0.1); releasing.append(time.monotonic())
        with cf.ThreadPoolExecutor(2) as pool: a, b = pool.submit(reader), pool.submit(writer); b.result(); a.result()
        self.assertEqual(read[0][0], b'whole'); self.assertGreaterEqual(read[0][1], releasing[0])   # not "absent": the read completed after the batch released, as on one connection

    def test_recovery_waits_for_readers_being_opened_or_queried(self):
        # A reader's connection belongs to this database until its query finishes. Recovery used to clear the registry between registration and lookup (KeyError), close a
        # connection during fetchall, or replace the database while a connection to the old file was still being opened. Pause real SQLite readers at both lifetime boundaries.
        for stage in ('open', 'fetch', 'failed_fetch'):
            with self.subTest(stage=stage): self.reader_recovery(stage)

    def reader_recovery(self, stage):
        connect = sqlite3.connect
        entered, release, recovering, recovered = (threading.Event() for _ in range(4))
        store = shader_cache.Store(self.root / f'{stage}.db', self.said.append); self.addCleanup(store.close)
        store.put('entry', b'before recovery')
        def pause():
            entered.set()
            if not release.wait(10): raise TimeoutError('the reader was not released')
        class Cursor(sqlite3.Cursor):
            def fetchall(self):
                if stage != 'open': pause()
                if stage == 'failed_fetch': raise sqlite3.DatabaseError('database disk image is malformed')
                return super().fetchall()
        class Reader(sqlite3.Connection):
            def execute(self, sql, args=()): return self.cursor(factory=Cursor).execute(sql, args)
            def close(self):
                if entered.is_set() and not release.is_set(): raise AssertionError('closed an active reader')
                super().close()
        def opening(*args, **kwargs):
            if kwargs.get('uri'):
                db = connect(*args, factory=Reader, **kwargs)
                if stage == 'open': pause()
                return db
            return connect(*args, **kwargs)
        def recover():
            recovering.set()
            with store.lock: store._damage(sqlite3.DatabaseError('database disk image is malformed'))
            recovered.set()
        with mock.patch.object(shader_cache.sqlite3, 'connect', opening), cf.ThreadPoolExecutor(2) as pool:
            read = pool.submit(store.get, 'entry')
            try:
                self.assertTrue(entered.wait(10))
                recovery = pool.submit(recover)
                self.assertTrue(recovering.wait(10))
                self.assertFalse(recovered.wait(0.1), 'recovery replaced a database with an active reader')
            finally: release.set()
            self.assertEqual(read.result(10), None if stage == 'failed_fetch' else b'before recovery')
            recovery.result(10)
        self.assertTrue(recovered.is_set()); self.assertEqual(store.readers, {})
        store.put('entry', b'after recovery')
        with cf.ThreadPoolExecutor(1) as pool: self.assertEqual(pool.submit(store.get, 'entry').result(10), b'after recovery')

    def test_parallel_queries_keep_independent_reader_lifetimes(self):
        # The lifetime guard must not serialize unrelated readers: both queries need to enter SQLite before either one finishes.
        self.store.put('entry', b'parallel'); together = threading.Barrier(2)
        connect = sqlite3.connect
        class Reader(sqlite3.Connection):
            def execute(self, sql, args=()):
                together.wait(10)
                return super().execute(sql, args)
        def opening(*args, **kwargs): return connect(*args, factory=Reader, **kwargs)
        with mock.patch.object(shader_cache.sqlite3, 'connect', opening), cf.ThreadPoolExecutor(2) as pool:
            reads = [pool.submit(self.store.get, 'entry') for _ in range(2)]
            self.assertEqual([r.result(10) for r in reads], [b'parallel', b'parallel'])

    def test_one_file_is_left(self):
        self.store.put('x', b'1'); self.store.close()
        self.assertEqual(os.listdir(self.root), ['cas.db'])
        again = shader_cache.Store(self.path); self.addCleanup(again.close)
        self.assertEqual(again.get('x'), b'1')

    def test_network_fs_uses_delete_journal_normal_sync_and_single_connection(self):
        # Network file systems (SMB, NFS, ...) avoid WAL's -shm mmap and synchronous=OFF, and stay single-connection across threads.
        wal_path = self.root / 'net.db'
        s0 = shader_cache.Store(wal_path); s0.put('k', b'v'); s0.close()
        for fs in ('smbfs', 'nfs', 'afpfs', 'webdav'):
            with self.subTest(fs=fs), mock.patch.object(shader_cache.vol_space, 'fs_type', return_value=fs):
                s = shader_cache.Store(wal_path, self.said.append)
                try:
                    self.assertTrue(s.network); self.assertFalse(s.wal)
                    self.assertEqual(s.db.execute('PRAGMA journal_mode').fetchone()[0].lower(), 'delete')
                    self.assertEqual(s.db.execute('PRAGMA synchronous').fetchone()[0], 1)   # NORMAL
                    self.assertEqual(s.get('k'), b'v')
                    s.put('k2', b'v2')
                    with cf.ThreadPoolExecutor(2) as pool:
                        self.assertEqual(list(pool.map(s.get, ('k', 'k2'))), [b'v', b'v2'])
                    self.assertEqual(s.readers, {})
                finally: s.close()

    def test_damage_increments_resets_across_batch_and_remote(self):
        self.assertEqual(self.store.resets, 0)
        with self.store.batch():
            self.store.put('before', b'1')
            self.store._damage(sqlite3.DatabaseError('database disk image is malformed'))
        self.assertEqual(self.store.resets, 1)
        self.assertIsNone(self.store.get('before'))
        # A malformed error raised during commit() inside batch() is also caught and increments resets.
        class BadCommit(sqlite3.Connection):
            def commit(self): raise sqlite3.DatabaseError('database disk image is malformed')
        connect = sqlite3.connect
        bad_path = self.root / 'bad-commit.db'
        with mock.patch.object(shader_cache.sqlite3, 'connect', lambda *a, **k: connect(*a, factory=BadCommit, **k)):
            bad = shader_cache.Store(bad_path, self.said.append)
        try:
            with bad.batch(): bad.put('during_commit', b'2')
            self.assertEqual(bad.resets, 1)
        finally: bad.close()
        # Served/Remote propagates resets to workers.
        here, there = shader_cache.multiprocessing.Pipe()
        served = shader_cache.Served(self.store, 0)
        worker_thread = threading.Thread(target=served._serve, args=(here,), daemon=True); worker_thread.start()
        try:
            remote = shader_cache.Remote(there, self.store.v2, self.store.resets)
            self.assertEqual(remote.resets, 1)
            with self.store.lock: self.store._damage(sqlite3.DatabaseError('database disk image is malformed'))
            self.assertIsNone(remote.get('missing'))
            self.assertEqual(remote.resets, 2)
        finally:
            there.close(); worker_thread.join(5); here.close()


class ReadOnly(Base):
    def overlay(self, source=None):
        s = shader_cache.Store(self.root / 'regress/cas.db', self.said.append, readonly=source or self.path)
        self.addCleanup(s.close)
        return s

    def test_fallback_local_precedence_and_source_unchanged(self):
        self.store.put(f'shader/{D1}/mac/k_b.metal', b'source')
        self.store.put('metallib/mac/a.metallib', b'library')
        self.store.put('variant/v/mac.metallib', b'variant')
        self.store.put('stage/build/mac/k', b'private'); self.store.put('metallib/filled.json', b'private'); self.store.put('index/k.json', b'private')
        self.store.close(); before = self.path.read_bytes(); stamp = self.path.stat().st_mtime_ns
        s = self.overlay()
        self.assertEqual(s.get(f'shader/{D1}/mac/k_b.metal'), b'source')
        self.assertTrue(s.has('metallib/mac/a.metallib'))
        self.assertEqual(s.names('variant/'), {'variant/v/mac.metallib'})
        for name in ('stage/build/mac/k', 'metallib/filled.json', 'index/k.json'):
            self.assertIsNone(s.get(name)); self.assertFalse(s.has(name)); self.assertNotIn(name, s.names(''))
        s.put('metallib/mac/a.metallib', b'local'); s.put('metallib/mac/new.metallib', b'new')
        self.assertEqual(s.get('metallib/mac/a.metallib'), b'local')
        self.assertEqual(s.names('metallib/mac/'), {'metallib/mac/a.metallib', 'metallib/mac/new.metallib'})
        s.delete_prefix('variant/'); self.assertEqual(s.get('variant/v/mac.metallib'), b'variant')
        assert s.readonly is not None and len(s.readonly.dbs) == 1   # the store opened over a read-only one, open
        with self.assertRaises(shader_cache.sqlite3.OperationalError): s.readonly.dbs[0][1].execute('DELETE FROM entry')
        s.close()
        self.assertEqual(self.path.read_bytes(), before); self.assertEqual(self.path.stat().st_mtime_ns, stamp)

    def test_committed_wal_is_visible_while_normal_build_is_open(self):
        s = self.overlay()
        self.store.put('metallib/mac/new.metallib', b'committed in WAL')
        self.assertEqual(s.get('metallib/mac/new.metallib'), b'committed in WAL')
        self.assertTrue(s.has('metallib/mac/new.metallib'))

    def test_missing_or_damaged_source_is_never_created_or_repaired(self):
        missing = self.root / 'absent/cas.db'; s = self.overlay(missing)
        self.assertIsNone(s.get('metallib/mac/x.metallib')); s.close()
        self.assertFalse(missing.parent.exists())
        damaged = self.root / 'damaged.db'; damaged.write_bytes(b'not a database' * 3000)
        before = damaged.read_bytes(); s = self.overlay(damaged)
        self.assertIsNone(s.get('metallib/mac/x.metallib')); s.put('new', b'works')
        self.assertEqual(s.get('new'), b'works'); self.assertEqual(damaged.read_bytes(), before)
        self.assertEqual(len(self.said), 1)

    def test_historical_builder_uses_harness_reader_including_forked_workers(self):
        self.store.put('metallib/mac/a.metallib', b'library'); self.store.close()
        before = hashlib.sha256(self.path.read_bytes()).digest()
        script = self.root / 'old/build.py'; script.parent.mkdir()
        (script.parent / 'shader_cache.py').write_text('raise AssertionError("historical cache reader was used")\n')
        script.write_text('''import atexit, multiprocessing, os, shader_cache, sys
s = shader_cache.Store(sys.argv[1]); atexit.register(s.close)
assert s.get('metallib/mac/a.metallib') == b'library'
served = shader_cache.Served(s, 1)
def worker():
    remote = served.worker()
    assert remote.get('metallib/mac/a.metallib') == b'library'
    remote.put('metallib/mac/new.metallib', b'new')
p = multiprocessing.get_context('fork').Process(target=worker)
p.start(); served.start(); p.join(20)
assert p.exitcode == 0, p.exitcode
''')
        dest = self.root / 'regress.db'
        r = subprocess.run([sys.executable, shader_cache.__file__, '--run', '--readonly', str(self.path), str(script), str(dest)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        s = shader_cache.Store(dest); self.addCleanup(s.close)
        self.assertEqual(s.get('metallib/mac/new.metallib'), b'new')
        self.assertIsNone(s.get('metallib/mac/a.metallib'))   # reading the fallback does not copy it
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).digest(), before)


class Bounded(Base):
    def fill(self):
        for i in range(12):
            d = f'{i:064x}'; data = os.urandom(220000)
            self.store.put(f'shader/{d}/mac/k_b.metal', data, i)
            self.store.put(f'shader/{d}/mac/k_b.json', b'{}', i)
            self.store.put(f'metallib/mac/{d}.metallib', data, i)
            self.store.put(f'metallib/mac/{d}_x.metallib', b'split', i)
            self.store.put(f'variant/{d}/mac.metallib', data, i)
            self.store.put(f'variant/{d}/metal', b'variant source', i)
        self.store.put('metallib/filled.json', b'{}', 99)
        self.store.put('stage/stopped/mac/k', os.urandom(300000), 99)

    def test_physical_limit_dedup_and_whole_groups(self):
        self.fill()
        self.store.trim(1 << 20)
        self.assertLessEqual(self.path.stat().st_size, 1 << 20)
        self.assertFalse(self.store.has('metallib/filled.json')); self.assertFalse(self.store.names('stage/'))
        names = self.store.names('')
        self.assertIn(f'metallib/mac/{11:064x}.metallib', names)
        for i in range(12):
            d = f'{i:064x}'
            self.assertEqual(f'shader/{d}/mac/k_b.metal' in names, f'shader/{d}/mac/k_b.json' in names)
            self.assertEqual(f'metallib/mac/{d}.metallib' in names, f'metallib/mac/{d}_x.metallib' in names)
            self.assertEqual(f'variant/{d}/mac.metallib' in names, f'variant/{d}/metal' in names)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM blob WHERE id NOT IN (SELECT blob FROM entry)').fetchone()[0], 0)

    def test_failed_build_is_trimmed_when_last_user_leaves(self):
        with self.assertRaises(RuntimeError):
            with shader_cache.bounded(self.path, 1 << 20, self.said.append):
                self.fill()
                raise RuntimeError('build failed')
        self.assertLessEqual(self.path.stat().st_size, 1 << 20)

    def test_replaced_unreferenced_blobs_are_reclaimed_before_evicting_live_entries(self):
        for i in range(12): self.store.put('index/k.json', os.urandom(200000), i)
        self.store.put('index/k.json', b'current', 99)
        self.assertEqual(self.store.trim(1 << 20), 0)
        self.assertLessEqual(self.path.stat().st_size, 1 << 20)
        self.assertEqual(self.store.get('index/k.json'), b'current')

    def test_another_process_using_cache_prevents_eviction(self):
        self.fill(); self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        code = "import fcntl,sys; f=open(sys.argv[1], 'a'); fcntl.flock(f,fcntl.LOCK_SH); print('held',flush=True); sys.stdin.read()"
        p = subprocess.Popen([sys.executable, '-c', code, str(self.path) + '.lock'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert p.stdout is not None
        try:
            self.assertEqual(p.stdout.readline().strip(), 'held')
            before = self.store.names('')
            with shader_cache.bounded(self.path, 1 << 20, self.said.append): pass
            self.assertEqual(self.store.names(''), before)
        finally:
            p.communicate(timeout=10)
        with shader_cache.bounded(self.path, 1 << 20, self.said.append): pass
        self.assertLessEqual(self.path.stat().st_size, 1 << 20)

    def test_writer_is_protected_without_a_live_harness(self):
        # No parent bounded() lease: the builder itself must protect its staged outputs until it exits.
        source = self.root / 'normal.db'; source.write_bytes(b'')
        code = ("import atexit,os,sys; sys.path.insert(0,sys.argv[1]); import shader_cache\n"
                "s=shader_cache.Store(sys.argv[2], readonly=sys.argv[3]); atexit.register(s.close)\n"
                "for i in range(12): s.put(f'stage/build/{i}',os.urandom(200000))\n"
                "s.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')\n"
                "print('ready',flush=True); sys.stdin.read()\n")
        p = subprocess.Popen([sys.executable, '-c', code, str(REPO / 'dm/tools'), str(self.path), str(source)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert p.stdout is not None
        try:
            self.assertEqual(p.stdout.readline().strip(), 'ready')
            before = self.store.names('stage/')
            with shader_cache.bounded(self.path, 1 << 20, self.said.append): pass
            self.assertEqual(self.store.names('stage/'), before)
            self.assertGreater(self.path.stat().st_size, 1 << 20)
        finally:
            p.communicate(timeout=10)
        self.assertEqual(p.returncode, 0)
        with shader_cache.bounded(self.path, 1 << 20, self.said.append): pass
        self.assertLessEqual(self.path.stat().st_size, 1 << 20)


class Writers(Base):
    def test_threads_share_it(self):
        def work(i):
            for j in range(200):
                self.store.put(f't{i}/{j}', f'{i}.{j}'.encode()); self.assertEqual(self.store.get(f't{i}/{j}'), f'{i}.{j}'.encode())
        ts = [threading.Thread(target=work, args=(i,)) for i in range(8)]
        for t in ts: t.start()
        for t in ts: t.join()
        self.assertEqual(len(self.store.names('t')), 1600)

    def test_a_batch_is_all_or_nothing(self):
        with self.assertRaises(ZeroDivisionError):
            with self.store.batch():
                self.store.put('a', b'1'); self.store.put('b', b'2'); raise ZeroDivisionError
        self.assertEqual(self.store.names(''), set())
        with self.store.batch():
            with self.store.batch(): self.store.put('a', b'1')
            self.store.put('b', b'2')
        self.assertEqual(self.store.names(''), {'a', 'b'})

    def full_after(self, pages):   # the file may grow by this many pages more: SQLite then answers SQLITE_FULL, as on a full drive
        n = self.store.db.execute('PRAGMA page_count').fetchone()[0]; self.store.db.execute(f'PRAGMA max_page_count={n + pages}')

    def test_a_full_drive_fails_the_whole_batch(self):   # SQLite ends the transaction itself on SQLITE_FULL: an earlier write must not be lost while a later one lands outside the batch
        self.store.put('before', b'0'); self.full_after(2)
        with self.store.batch():
            self.store.put('a', b'small'); self.store.put('b', os.urandom(200000)); self.store.put('c', b'small too')
        self.assertTrue(self.store.full); self.assertEqual(self.store.names(''), {'before'})
        self.assertEqual(len([m for m in self.said if m.startswith('[RED]')]), 1)
        self.store.put('d', b'1'); self.assertFalse(self.store.has('d'))   # the build goes on without the cache

    def test_a_failed_commit_fails_the_batch(self):
        class Db:   # the connection, whose commit finds the drive full
            def __init__(self, db): self.db = db
            def __getattr__(self, name): return getattr(self.db, name)
            def commit(self): raise sqlite3.OperationalError('database or disk is full')
        real = self.store.db
        with mock.patch.object(self.store, 'db', Db(real)), self.store.batch(): self.store.put('a', b'1')
        self.assertTrue(self.store.full); self.assertFalse(real.in_transaction); self.assertEqual(self.store.names(''), set())

    def test_processes_share_it(self):   # regress.py's chain builds and the NSP script on one game's file
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import shader_cache\ns = shader_cache.Store(sys.argv[2])\n"
                "for j in range(300): s.put(f'{sys.argv[3]}/{j}', sys.argv[3].encode() * 1000); assert s.get(f'{sys.argv[3]}/{j}') == sys.argv[3].encode() * 1000\ns.close()\n")
        ps = [subprocess.Popen([sys.executable, '-c', code, str(REPO / 'dm/tools'), str(self.path), f'p{i}']) for i in range(4)]
        self.assertEqual([p.wait() for p in ps], [0, 0, 0, 0])
        self.assertEqual(len(self.store.names('p')), 1200)

    def test_forked_workers_share_it(self):   # dmsh_build.py's worker processes: forks of a process that has the file open, their calls made by that process
        self.store.close()
        self.assertEqual(forked_stores(self.path, str(self.root)), EXPECT)

    def test_forked_workers_with_apples_sqlite(self):   # the same with a Python whose SQLite is Apple's, where a fork that opens the file is killed
        probe = "import _sqlite3, subprocess; print(subprocess.run(['otool', '-L', _sqlite3.__file__], capture_output=True, text=True).stdout)"
        try: libs = subprocess.run([APPLE_PYTHON, '-c', probe], capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.TimeoutExpired): libs = ''
        if '/usr/lib/libsqlite3.dylib' not in libs: self.skipTest(f"no {APPLE_PYTHON} with Apple's SQLite")
        self.store.close()
        code = "import sys; sys.path.insert(0, sys.argv[1]); import test_shader_cache as t; assert t.forked_stores(sys.argv[2], sys.argv[3]) == t.EXPECT, 'results differ'"
        r = subprocess.run([APPLE_PYTHON, '-c', code, str(Path(__file__).parent), str(self.path), str(self.root)], capture_output=True, text=True, timeout=300)
        self.assertEqual((r.returncode, r.stderr), (0, ''))

    def test_worker_dying_in_a_batch(self):   # its batch is rolled back and the store goes on
        import concurrent.futures as cf, multiprocessing
        global SERVED; SERVED = shader_cache.Served(self.store, 2)
        with cf.ProcessPoolExecutor(2, mp_context=multiprocessing.get_context('fork'), initializer=worker_start) as ex:
            ex.submit(int).result(); SERVED.start()
            with self.assertRaises(cf.process.BrokenProcessPool): ex.submit(dies_in_batch, 0).result()
        t = threading.Thread(target=lambda: self.store.put('alive', b'a')); t.start(); t.join(20)
        self.assertFalse(t.is_alive()); self.assertFalse(self.store.has('dead')); self.assertTrue(self.store.has('alive'))


    def test_a_killed_writer_loses_only_what_it_had_not_committed(self):
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import shader_cache\ns = shader_cache.Store(sys.argv[2]); s.put('done', b'1')\n"
                "s.db.execute('BEGIN IMMEDIATE'); s.put('half', b'2'); os.kill(os.getpid(), 9)\n")
        subprocess.run([sys.executable, '-c', code, str(REPO / 'dm/tools'), str(self.path)])
        self.assertEqual(self.store.names(''), {'done'})

    def test_remote_blob_ids(self):
        import concurrent.futures as cf, multiprocessing
        global SERVED; SERVED = shader_cache.Served(self.store, 1)
        self.store.put('stage/a/1', b'same'); self.store.put('stage/a/2', b'same'); self.store.put('stage/a/3', b'other')
        with cf.ProcessPoolExecutor(1, mp_context=multiprocessing.get_context('fork'), initializer=worker_start) as ex:
            ex.submit(int).result(); SERVED.start()
            ids = ex.submit(remote_blob_ids, 'stage/a/').result()
        self.assertEqual(set(ids), {'stage/a/1', 'stage/a/2', 'stage/a/3'})
        self.assertEqual(ids['stage/a/1'], ids['stage/a/2'])
        self.assertNotEqual(ids['stage/a/1'], ids['stage/a/3'])


class Damage(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.path = Path(t.name) / 'cas.db'; self.said = []

    def test_a_file_that_is_no_database_costs_the_work_it_held(self):
        self.path.write_bytes(b'not a database at all' * 2000)
        s = shader_cache.Store(self.path, self.said.append); self.addCleanup(s.close)
        self.assertIn('[RED]', self.said[0])
        s.put('x', b'1'); self.assertEqual(s.get('x'), b'1')

    def test_damage_found_in_use(self):
        s = shader_cache.Store(self.path, self.said.append)
        for i in range(300): s.put(f'x{i}', os.urandom(40000))
        s.close()
        b = bytearray(self.path.read_bytes()); b[16384:len(b) // 2] = b'\xee' * (len(b) // 2 - 16384); self.path.write_bytes(b)
        s = shader_cache.Store(self.path, self.said.append)
        for i in range(300): s.get(f'x{i}')   # a miss or an entry, never an exception
        s.put('after', b'1'); self.assertEqual(s.get('after'), b'1')
        s.close()
        self.assertTrue(any('[RED]' in m for m in self.said))


class Prune(Base):
    def shader(self, digest, when):
        self.store.put(f'shader/{digest}/mac/k_b.metal', digest.encode() * 10, when); self.store.put(f'shader/{digest}/mac/k_b.metallib', b'L' + digest.encode(), when)

    def test_old_ones_go_with_their_bytes(self):
        now = time.time()
        for d in (D1, D2): self.shader(d, now - 100)
        self.shader(D3, now + 100); self.store.put('shader/notadigest/mac/x', b'k', now - 100); self.store.put('metallib/mac/m.metallib', b'L' + D2.encode(), now - 100)
        before = self.blobs()
        stored_src = self.store.db.execute('SELECT length(b.payload) FROM entry e JOIN blob b ON b.id=e.blob WHERE e.name=?', (f'shader/{D2}/mac/k_b.metal',)).fetchone()[0]
        self.assertEqual(self.store.prune_shaders({D1}, now), (1, stored_src))   # the source's stored bytes, not the library's
        self.assertEqual({n.split('/')[1] for n in self.store.names('shader/')}, {D1, D3, 'notadigest'})
        self.assertEqual(self.blobs(), before - 1)   # D2's source; its library's bytes stay under metallib/
        self.assertEqual(self.store.get('metallib/mac/m.metallib'), b'L' + D2.encode())

    def test_the_file_gives_back_its_pages(self):
        now = time.time()
        for i in range(40): self.store.put(f'shader/{i:064x}/mac/k_b.metal', os.urandom(100000), now - 100)
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)'); big = self.path.stat().st_size
        self.assertEqual(self.store.prune_shaders(set(), now)[0], 40)
        self.store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        self.assertLess(self.path.stat().st_size, big // 4)


class Generations(unittest.TestCase):   # one file per chain: a build writes its own, copies the Metal compiles it reads from older ones, and the older ones go whole after it
    A, B, C = '0123456789ab', 'bbbbbbbbbbbb', 'cccccccccccc'

    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.d = Path(t.name); self.said = []

    def file(self, name, entries, when):   # a generation holding entries, last written at when
        s = shader_cache.Store(self.d / name)
        for n, data in entries.items(): s.put(n, data)
        s.close(); os.utime(self.d / name, (when, when))

    def names(self, path):
        s = shader_cache.Store(path); self.addCleanup(s.close)
        return set(s.names(''))

    def test_older_compiles_are_copied_on_read(self):
        now = time.time()
        self.file('cas.db', {'metallib/mac/old.metallib': b'legacy', 'index/k.json': b'old chain'}, now - 300)
        self.file(f'cas-{self.B}.db', {'metallib/mac/m.metallib': b'B', 'metallib/mac/old.metallib': b'newer'}, now - 100)
        self.assertEqual([Path(p).name for p in shader_cache.generations(self.d)], [f'cas-{self.B}.db', 'cas.db'])   # newest first, the one file last
        s = shader_cache.for_chain(self.d, self.A)
        self.assertEqual(s.path, str(self.d / f'cas-{self.A}.db'))
        self.assertTrue(s.has('metallib/mac/m.metallib'))
        self.assertEqual(s.get('metallib/mac/old.metallib'), b'newer')   # the newest generation answers
        self.assertIsNone(s.get('index/k.json')); self.assertFalse(s.has('index/k.json'))   # bookkeeping is local
        s.close()
        self.assertEqual(self.names(self.d / f'cas-{self.A}.db'), {'metallib/mac/old.metallib'})   # what it read is its own now; what it only saw is not

    def test_older_generations_go_after_a_build(self):
        now = time.time()
        self.file('cas.db', {'metallib/ios/i.metallib': b'ios', 'metallib/mac/x.metallib': b'old mac', f'shader/{D1}/mac/k_b.metal': b'm'}, now - 300)
        self.file(f'cas-{self.B}.db', {'metallib/mac/b.metallib': b'B'}, now - 100)
        self.assertEqual(shader_cache.drop_generations(self.d, self.A, self.said.append), [])   # no file of its own: nothing goes
        self.file(f'cas-{self.A}.db', {'metallib/mac/a.metallib': b'A', f'shader/{D2}/mac/k_b.metal': b'a'}, now)
        open(self.d / 'cas.db.lock', 'w').close()
        self.assertEqual(sorted(shader_cache.drop_generations(self.d, self.A, self.said.append)), [f'cas-{self.B}.db', 'cas.db'])
        self.assertEqual(sorted(p.name for p in self.d.iterdir()), [f'cas-{self.A}.db'])
        self.assertEqual(self.names(self.d / f'cas-{self.A}.db'), {'metallib/mac/a.metallib', 'metallib/ios/i.metallib', f'shader/{D2}/mac/k_b.metal'})   # iOS, which it compiled none of, kept
        self.assertIn('kept 1 ios Metal compiles of cas.db: this build compiled none for ios', self.said)
        self.assertEqual(shader_cache.drop_generations(self.d, self.A, self.said.append), [])

    def test_full_drive_keeps_the_old_generation_until_links_can_be_copied(self):
        now = time.time()
        old, cur = (self.d / f'cas-{chain}.db' for chain in (self.B, self.A))
        aliases = {f'metallib/mac/{i:064x}.metallib': b'base' for i in range(256)}
        self.file(old.name, aliases, now - 100)
        self.file(cur.name, {f'shader/{D1}/mac/k_b.metallib': b'base', 'metallib/mac/side.metallib': b'side'}, now)
        store = shader_cache.Store(cur)
        pages = store.db.execute('PRAGMA page_count').fetchone()[0]
        store.db.execute(f'PRAGMA max_page_count={pages}')
        with mock.patch.object(shader_cache, 'Store', return_value=store):
            self.assertEqual(shader_cache.drop_generations(self.d, self.A, self.said.append), [])
        self.assertTrue(old.exists())
        self.assertEqual(len([m for m in self.said if m.startswith('[RED]')]), 1)
        self.assertEqual(shader_cache.drop_generations(self.d, self.A, self.said.append), [old.name])
        self.assertTrue(aliases.keys() <= self.names(cur))

    def test_only_a_nonempty_wal_changes_generation_order(self):
        now = time.time()
        a, b = (self.d / f'cas-{chain}.db' for chain in (self.A, self.B))
        self.file(a.name, {}, now - 300)
        self.file(b.name, {}, now - 100)
        wal = Path(str(a) + '-wal')
        wal.touch()
        self.assertEqual(shader_cache.generations(self.d), [str(b), str(a)])
        wal.write_bytes(b'pending writes')
        self.assertEqual(shader_cache.generations(self.d), [str(a), str(b)])

    def test_shader_keeps_metal_lookup_past_a_stopped_generation(self):
        now = time.time()
        source = f'shader/{D1}/mac/k_b.metallib'
        alias = 'metallib/mac/base.metallib'
        self.file(f'cas-{self.C}.db', {source: b'base', alias: b'base', 'metallib/mac/unused.metallib': b'unused'}, now - 300)
        self.file(f'cas-{self.B}.db', {'metallib/mac/other.metallib': b'other'}, now - 100)
        s = shader_cache.for_chain(self.d, self.A)
        try: self.assertEqual(s.get(source), b'base')
        finally: s.close()
        shader_cache.drop_generations(self.d, self.A, self.said.append)
        self.assertEqual(self.names(self.d / f'cas-{self.A}.db'), {source, alias, 'metallib/mac/other.metallib'})

    def test_corrupt_tail_generation_is_dropped_and_older_healthy_generation_supplies_target(self):
        # Issue #4288: tail-page corruption in a stale generation passes _ReadOnly's LIMIT 1 probe and raises DatabaseError in Store.take().
        # It must be skipped once (without flipping links_only), dropped at the end, and let an older healthy generation supply the unbuilt target.
        now = time.time()
        self.file(f'cas-{self.C}.db', {'metallib/ios/good.metallib': b'ios-good', 'metallib/mac/alias.metallib': b'shared'}, now - 300)
        bad = self.d / f'cas-{self.B}.db'
        entries = {f'metallib/{t}/{i:04d}.metallib': bytes([i % 251]) + os.urandom(8192) for t in ('mac', 'ios') for i in range(120)}
        self.file(bad.name, entries, now - 100)
        raw = bytearray(bad.read_bytes())
        raw[-16384 * 6:] = b'\xee' * (16384 * 6)
        bad.write_bytes(raw)
        os.utime(bad, (now - 100, now - 100))
        self.file(f'cas-{self.A}.db', {'metallib/mac/a.metallib': b'A', f'shader/{D1}/mac/k_b.metallib': b'shared'}, now)
        gone = shader_cache.drop_generations(self.d, self.A, self.said.append)
        self.assertEqual(sorted(gone), [f'cas-{self.B}.db', f'cas-{self.C}.db'])
        self.assertEqual([p.name for p in self.d.iterdir()], [f'cas-{self.A}.db'])
        self.assertEqual(self.names(self.d / f'cas-{self.A}.db'), {'metallib/mac/a.metallib', f'shader/{D1}/mac/k_b.metallib', 'metallib/mac/alias.metallib', 'metallib/ios/good.metallib'})
        red = [m for m in self.said if m.startswith('[RED]') and bad.name in m]
        self.assertEqual(len(red), 1)
        self.assertIn('damaged and is dropped', red[0])

    def test_corrupt_current_generation_keeps_older_generations(self):
        # When main (not the attached older generation) is damaged during take() — either in INSERT or in batch() commit() —
        # main is reset and older healthy generations must be preserved rather than dropped.
        for stage in ('execute', 'commit'):
            with self.subTest(stage=stage): self._check_corrupt_current_generation(stage)

    def _check_corrupt_current_generation(self, stage):
        sub = self.d / stage; sub.mkdir()
        now = time.time()
        old, cur = sub / f'cas-{self.B}.db', sub / f'cas-{self.A}.db'
        s_old = shader_cache.Store(old); s_old.put('metallib/ios/good.metallib', b'ios-good'); s_old.close(); os.utime(old, (now - 100, now - 100))
        s_cur = shader_cache.Store(cur); s_cur.put('metallib/mac/a.metallib', b'A'); s_cur.close(); os.utime(cur, (now, now))
        connect, said = sqlite3.connect, []

        class BadMain(sqlite3.Connection):
            def execute(self, sql, *args):
                if stage == 'execute' and sql.startswith('INSERT OR IGNORE INTO main.'):
                    raise sqlite3.DatabaseError('database disk image is malformed')
                return super().execute(sql, *args)

            def commit(self):
                if stage == 'commit':
                    raise sqlite3.DatabaseError('database disk image is malformed')
                return super().commit()

        real_store = shader_cache.Store
        first = True
        def opening(*args, **kwargs):
            nonlocal first
            if first and not kwargs.get('uri'):
                first = False
                return connect(*args, factory=BadMain, **kwargs)
            return connect(*args, **kwargs)

        with mock.patch.object(shader_cache.sqlite3, 'connect', opening):
            self.assertEqual(shader_cache.drop_generations(sub, self.A, said.append), [])
        self.assertTrue(old.exists())
        self.assertTrue(any('is damaged, and is made anew' in m for m in said))
        self.assertFalse(any('damaged and is dropped' in m for m in said))
        s_check = real_store(old); self.addCleanup(s_check.close)
        self.assertEqual(s_check.get('metallib/ios/good.metallib'), b'ios-good')

    def test_a_folder_as_the_read_only_cache(self):   # regress.py's fallback reads the player's generations, never copying them
        now = time.time()
        self.file(f'cas-{self.B}.db', {'metallib/mac/m.metallib': b'B'}, now - 100); self.file('cas.db', {'variant/v/x': b'v'}, now - 300)
        s = shader_cache.Store(self.d / 'regress/cas.db', readonly=self.d); self.addCleanup(s.close)
        self.assertEqual((s.get('metallib/mac/m.metallib'), s.get('variant/v/x')), (b'B', b'v'))
        self.assertEqual(s._run('SELECT count(*) FROM entry')[0][0], 0)


class Adopt(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root = Path(t.name); self.old = self.root / 'cas'; self.path = self.root / 'cas.db'; self.said = []

    def fill(self):
        for name, data in (('metallib/mac/ab/abcd.metallib', b'compiled'), ('metallib/mac/ab/abcd_x.metallib', b'cut'), ('metallib/ios/cd/cdef.metallib', b'ios'), ('metallib/filled.json', b'{}'),
                           (f'shader/{D1}/mac/k_b.metal', b'old chain'), ('index/k.json', b'{}'), ('variant/ee/metal', b'msl'), ('variant/ee/mac.metallib', b'v'), ('metallib/mac/ab/._abcd.metallib', b'appledouble')):
            p = self.old / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)

    def check(self):
        s = shader_cache.Store(self.path)
        self.assertEqual(s.names(''), {'metallib/mac/abcd.metallib', 'metallib/mac/abcd_x.metallib', 'metallib/ios/cdef.metallib'})
        self.assertEqual(s.get('metallib/mac/abcd.metallib'), b'compiled')
        s.close()
        self.assertEqual(sorted(os.listdir(self.root)), ['cas.db'])

    def test_a_folder(self):
        self.fill(); self.assertEqual(shader_cache.adopt(self.old, self.path, self.said.append), 3); self.check()

    def test_a_tar_read_without_unpacking(self):
        self.fill()
        with tarfile.open(f'{self.old}.tar', 'w', format=tarfile.PAX_FORMAT) as t: t.add(self.old, '.')
        import shutil; shutil.rmtree(self.old)
        self.assertEqual(shader_cache.adopt(self.old, self.path, self.said.append), 3); self.check()

    def test_a_damaged_tar_costs_what_it_held(self):
        Path(f'{self.old}.tar').write_bytes(b'not a tar' * 100)
        self.assertEqual(shader_cache.adopt(self.old, self.path, self.said.append), 0)
        self.assertFalse(Path(f'{self.old}.tar').exists()); self.assertTrue(any('[RED]' in m for m in self.said))

    def test_nothing_there(self):
        self.assertEqual(shader_cache.adopt(self.old, self.path, self.said.append), 0)
        self.assertEqual(os.listdir(self.root), []); self.assertFalse(shader_cache.exists(self.path))

    def test_what_a_stopped_build_left(self):
        for p in (f'{self.old}.gone', f'{self.old}.unpack'): os.makedirs(p); (Path(p) / 'x').write_bytes(b'1')
        Path(f'{self.old}.tar.part').write_bytes(b'1')
        shader_cache.adopt(self.old, self.path, self.said.append)
        self.assertEqual(os.listdir(self.root), [])


def _make_v1(path, entries):
    """Create a legacy v1 raw compile cache (blob(id, hash, data)) as written before inline Zstd compression."""
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute('CREATE TABLE blob(id INTEGER PRIMARY KEY, hash BLOB UNIQUE NOT NULL, data BLOB NOT NULL)')
        db.execute('CREATE TABLE entry(name TEXT PRIMARY KEY, blob INTEGER NOT NULL, mtime REAL NOT NULL) WITHOUT ROWID')
        for name, data in entries.items():
            h = hashlib.blake2b(data, digest_size=16).digest()
            row = db.execute('SELECT id FROM blob WHERE hash=?', (h,)).fetchone()
            bid = row[0] if row else db.execute('INSERT INTO blob(hash, data) VALUES(?, ?)', (h, data)).lastrowid
            db.execute('INSERT OR REPLACE INTO entry(name, blob, mtime) VALUES(?, ?, ?)', (name, bid, 100.0))
        db.commit()


@unittest.skipIf(shader_cache.zstd is None, 'zstd module unavailable')
class Compression(Base):
    def test_inline_compression_and_incompressible_fallback(self):
        text = b'kernel void main0() { /* shader source */ }\n' * 1000
        rand = os.urandom(4096)
        tiny = b'short'
        self.store.put('text', text); self.store.put('rand', rand); self.store.put('tiny', tiny)
        self.assertEqual((self.store.get('text'), self.store.get('rand'), self.store.get('tiny')), (text, rand, tiny))
        rows = {n: (c, l) for n, c, l in self.store.db.execute('SELECT e.name, b.codec, length(b.payload) FROM entry e JOIN blob b ON b.id=e.blob')}
        self.assertEqual(rows['text'][0], shader_cache.ZSTD)
        self.assertLess(rows['text'][1], len(text) // 10)
        self.assertEqual(rows['rand'], (shader_cache.RAW, len(rand)))
        self.assertEqual(rows['tiny'], (shader_cache.RAW, len(tiny)))

    def test_older_checkout_fails_closed(self):
        self.store.put('metallib/mac/a.metallib', b'library' * 500)
        with self.assertRaisesRegex(sqlite3.OperationalError, 'no such column'):
            self.store.db.execute('SELECT b.data FROM entry e JOIN blob b ON b.id=e.blob WHERE e.name=?', ('metallib/mac/a.metallib',))

    def test_legacy_v1_read_write_generation_copy_and_take(self):
        payload = b'compiled metal library ' * 400
        d = self.root / 'mig'; d.mkdir()
        v1 = d / 'cas.db'
        _make_v1(v1, {'metallib/mac/m.metallib': payload, 'metallib/ios/i.metallib': payload + b'ios'})
        # Opening an existing v1 file keeps it readable and writable in place.
        s1 = shader_cache.Store(v1, self.said.append); self.addCleanup(s1.close)
        self.assertFalse(s1.v2)
        self.assertEqual(s1.get('metallib/mac/m.metallib'), payload)
        s1.put('metallib/mac/n.metallib', payload + b'new'); s1.close()
        # Migrating from v1 older generation into a new v2 generation compresses on read and on take().
        a, b = 'aaaaaaaaaaaa', 'bbbbbbbbbbbb'
        sa = shader_cache.for_chain(d, a, self.said.append); self.addCleanup(sa.close)
        self.assertTrue(sa.v2)
        self.assertEqual(sa.get('metallib/mac/m.metallib'), payload)
        self.assertEqual(sa.db.execute('SELECT codec FROM blob').fetchone()[0], shader_cache.ZSTD)
        self.assertEqual(sa.take(v1, 'metallib/ios/'), 1)
        self.assertEqual(sa.get('metallib/ios/i.metallib'), payload + b'ios')
        self.assertTrue(all(c == shader_cache.ZSTD for c, in sa.db.execute('SELECT codec FROM blob')))
        sa.close()
        # Copying from a v2 older generation into a newer v2 generation must not re-encode already-compressed blobs.
        sb = shader_cache.for_chain(d, b, self.said.append); self.addCleanup(sb.close)
        with mock.patch.object(shader_cache, '_encode', side_effect=AssertionError('re-encoded v2 blob')):
            self.assertEqual(sb.get('metallib/mac/m.metallib'), payload)
            self.assertEqual(sb.take(d / f'cas-{a}.db', 'metallib/ios/'), 1)
        self.assertEqual(sb.get('metallib/ios/i.metallib'), payload + b'ios')
        # Taking from v2 into a v1 store decodes back to raw bytes.
        v1_dst = d / 'v1_dst.db'; _make_v1(v1_dst, {})
        sd = shader_cache.Store(v1_dst, self.said.append); self.addCleanup(sd.close)
        self.assertEqual(sd.take(d / f'cas-{b}.db', 'metallib/mac/'), 1)
        self.assertEqual(sd.get('metallib/mac/m.metallib'), payload)

    def test_corrupt_zstd_frame_recovers_local_and_ignores_readonly(self):
        payload = b'shader source ' * 500
        self.store.put('metallib/mac/a.metallib', payload)
        self.store.db.execute('UPDATE blob SET payload=?', (b'not a valid zstd frame',))
        self.assertIsNone(self.store.get('metallib/mac/a.metallib'))
        self.assertTrue(any('[RED]' in m for m in self.said))
        self.store.put('metallib/mac/a.metallib', payload)
        self.assertEqual(self.store.get('metallib/mac/a.metallib'), payload)
        # Corrupt Zstd in a read-only fallback is ignored without altering the fallback file, and falls through to the next file.
        good = self.root / 'good.db'; sg = shader_cache.Store(good); sg.put('metallib/mac/a.metallib', b'from good'); sg.close()
        bad = self.root / 'bad.db'; sb = shader_cache.Store(bad); sb.put('metallib/mac/a.metallib', payload); sb.db.execute('UPDATE blob SET payload=?', (b'corrupt',)); sb.close()
        before = bad.read_bytes()
        ro = shader_cache._ReadOnly([bad, good], self.said.append); self.addCleanup(ro.close)
        self.assertEqual(ro.get('metallib/mac/a.metallib'), b'from good')
        self.assertEqual(bad.read_bytes(), before)
        # A corrupt older generation never poisons a new generation (either directly or via get_raw).
        fresh = shader_cache.Store(self.root / 'fresh.db', self.said.append, older=[bad, good]); self.addCleanup(fresh.close)
        self.assertEqual(fresh.get('metallib/mac/a.metallib'), b'from good')
        self.assertEqual(fresh.get('metallib/mac/a.metallib'), b'from good')   # copied the valid entry, not the corrupt one

    def test_missing_codec_and_unknown_codec_preserve_cache(self):
        payload = b'precious shader ' * 500
        self.store.put('keep', payload); self.store.close()
        with mock.patch.object(shader_cache, 'zstd', None):
            s = shader_cache.Store(self.path, self.said.append); self.addCleanup(s.close)
            with self.assertRaisesRegex(RuntimeError, 'backports.zstd'): s.get('keep')
            self.assertEqual(s.db.execute('SELECT count(*) FROM blob').fetchone()[0], 1)   # never wiped as damaged
            s.close()
            raw_store = shader_cache.Store(self.root / 'no_zstd.db', self.said.append); self.addCleanup(raw_store.close)
            raw_store.put('raw', payload)
            self.assertEqual(raw_store.get('raw'), payload)
            self.assertEqual(raw_store.db.execute('SELECT codec FROM blob').fetchone()[0], shader_cache.RAW)
        s = shader_cache.Store(self.path, self.said.append); self.addCleanup(s.close)
        self.assertEqual(s.get('keep'), payload)
        s.db.execute('UPDATE blob SET codec=99')
        with self.assertRaisesRegex(RuntimeError, 'codec 99'): s.get('keep')
        self.assertEqual(s.db.execute('SELECT count(*) FROM blob').fetchone()[0], 1)

    def test_remote_corrupt_zstd_falls_back_to_parent_recovery(self):
        import multiprocessing
        payload = b'worker shader ' * 500
        self.store.put('metallib/mac/bad.metallib', payload)
        self.store.db.execute('UPDATE blob SET payload=?', (b'bad zstd',))
        served = shader_cache.Served(self.store, 1)
        def check_worker():
            remote = served.worker()
            assert remote.get('metallib/mac/bad.metallib') is None
            remote.put('metallib/mac/ok.metallib', payload)
            assert remote.get('metallib/mac/ok.metallib') == payload
        p = multiprocessing.get_context('fork').Process(target=check_worker)
        p.start(); served.start(); p.join(20)
        self.assertEqual(p.exitcode, 0)
        self.assertEqual(self.store.get('metallib/mac/ok.metallib'), payload)
        self.assertTrue(any('[RED]' in m for m in self.said))


if __name__ == '__main__': unittest.main()
