#!/usr/bin/env python3
"""Audit a downloaded prewarm inbox, import seeds, and clean up processed captures."""

import argparse
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
import ctypes
from dataclasses import dataclass, field
import gzip
import hashlib
from itertools import islice
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
import tempfile
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import TypeVar

REPO = Path(__file__).resolve().parents[1]
GAMES = REPO / 'dm/games'
NVN = REPO / 'dm/gfx/nvn'
SHADER_TOOLS = NVN.parent / 'tools'
PARSER_SOURCE = REPO / 'dm/tools/prewarm_skey.c'
sys.path[:0] = [str(GAMES), str(SHADER_TOOLS), str(PARSER_SOURCE.parent)]
from dmsh_chain import table_pairs
from game import GZIP_MAGIC, Game, extra_dirs, gzip_bytes
from nacp import bundle_version

FILENAME = re.compile(r'([A-F0-9]{16})--([A-Za-z0-9][A-Za-z0-9 ._+()-]{0,63})--([a-f0-9]{64})\.tsv')
TITLE_ID = re.compile(r'[A-F0-9]{16}')
APP_TITLE_ID = re.compile(r'0[14]00[A-F0-9]{12}')
HASH = r'[a-f0-9]{16}'
LIBRARY = HASH + r'_b'
ROW = re.compile(rf'S\t{LIBRARY}\t[0-7]|C\t{LIBRARY}|G\t{HASH}\t{HASH}|(?:R\t|M\t(?:-|{LIBRARY})\t)[a-f0-9]+')
STAGES = {'vertex': '0', 'pixel': '1', 'geometry': '2', 'hull': '3', 'domain': '4',
          'compute': '5', 'task': '36', 'mesh': '47'}  # NVN2 task and mesh can use guest or host stage numbers.
HEADER = '# Prewarm seed list (shipped in the app, next to shader_map.tsv). See docs/development.md#prewarm-lists.\n'
FILTERED_HEADERS = ('# prewarm-filtered-v1', '# prewarm-filtered-v2')
FILTERED_HEADERS_BYTES = tuple(header.encode('ascii') for header in FILTERED_HEADERS)
IDENTITY = ('-c', 'user.name=seedds', '-c', 'user.email=seedds@gmail.com')
GEOMETRY_TABLES = ('geo_pairs.tsv', 'geo_mesh.tsv')
PARSE_BATCH_SIZE = 16384

ParsedPipeline = tuple[str, str, str, str, bytes]
RowKey = tuple[str | bytes, ...]
_T = TypeVar('_T')
_R = TypeVar('_R')


@dataclass(frozen=True)
class CaptureSpec:
    path: Path
    title: str
    version: str
    digest: str


@dataclass
class Capture:
    path: Path
    title: str
    version: str
    rows: list[str]
    file_stat: os.stat_result


@dataclass
class Update:
    path: Path
    original: bytes | None
    content: bytes
    name: str
    message: str
    remove: Path | None = None
    remove_original: bytes | None = None


@dataclass
class ImportPlan:
    updates: list[Update] = field(default_factory=list)
    captures_to_delete: list[tuple[Path, os.stat_result]] = field(default_factory=list)


class PipelineParser:
    """In-process wrapper around the compiled prewarm_skey shared library (thread-safe, GIL-releasing)."""

    def __init__(self, lib_path: Path) -> None:
        lib = ctypes.CDLL(str(lib_path))
        lib.prewarm_skey_size.argtypes = []
        lib.prewarm_skey_size.restype = ctypes.c_size_t
        lib.prewarm_parsed_size.argtypes = []
        lib.prewarm_parsed_size.restype = ctypes.c_size_t
        lib.prewarm_sparse_offset.argtypes = []
        lib.prewarm_sparse_offset.restype = ctypes.c_size_t
        lib.prewarm_sb_checked_offset.argtypes = []
        lib.prewarm_sb_checked_offset.restype = ctypes.c_size_t
        lib.prewarm_validate_rows.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t,
                                              ctypes.c_int, ctypes.c_size_t]
        lib.prewarm_validate_rows.restype = ctypes.c_size_t
        lib.prewarm_parse_batch.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
        lib.prewarm_parse_batch.restype = ctypes.c_size_t

        skey_size = int(lib.prewarm_skey_size())

        class ParsedRow(ctypes.Structure):
            vs: bytes
            fs: bytes
            valid: int
            vs_stage: int
            fs_stage: int
            pad: int
            norm: ctypes.Array[ctypes.c_uint8]
            _fields_ = [
                ('vs', ctypes.c_char * 24),
                ('fs', ctypes.c_char * 24),
                ('valid', ctypes.c_uint8),
                ('vs_stage', ctypes.c_uint8),
                ('fs_stage', ctypes.c_uint8),
                ('pad', ctypes.c_uint8),
                ('norm', ctypes.c_uint8 * skey_size),
            ]

        parsed_size = int(lib.prewarm_parsed_size())
        if ctypes.sizeof(ParsedRow) != parsed_size:
            raise RuntimeError(f'prewarm_parsed_t size mismatch ({ctypes.sizeof(ParsedRow)} != {parsed_size})')
        self._lib = lib
        self._row_type = ParsedRow
        self.legacy_offsets = (int(lib.prewarm_sparse_offset()), int(lib.prewarm_sb_checked_offset()))

    def validate_rows(self, data: bytes, offset: int = 0, *, allow_comments: bool = False, start_line: int = 2) -> int:
        return int(self._lib.prewarm_validate_rows(data, offset, len(data), 1 if allow_comments else 0, start_line))

    def parse_many(self, rows: Iterable[str],
                   cache: dict[str, ParsedPipeline | None] | None = None) -> dict[str, ParsedPipeline | None]:
        # A mesh pipeline's task key is separate from the state the native parser normalizes.
        row_queries: dict[str, str] = {}
        missing: list[str] = []
        seen_missing: set[str] = set()
        for row in rows:
            if row[:2] not in ('R\t', 'M\t') or row in row_queries:
                continue
            query = row if row[0] == 'R' else 'M\t' + row.rsplit('\t', 1)[1]
            row_queries[row] = query
            if (cache is None or query not in cache) and query not in seen_missing:
                seen_missing.add(query)
                missing.append(query)
        if not row_queries:
            return {}
        results: dict[str, ParsedPipeline | None] = cache if cache is not None else {}
        for start in range(0, len(missing), PARSE_BATCH_SIZE):
            chunk = missing[start:start + PARSE_BATCH_SIZE]
            payload = ('\n'.join(chunk) + '\n').encode('ascii')
            out = (self._row_type * len(chunk))()
            count = int(self._lib.prewarm_parse_batch(payload, len(payload), out, len(chunk)))
            if count != len(chunk):
                raise RuntimeError(f'prewarm_parse_batch returned {count} for {len(chunk)} queries')
            for query, parsed in zip(chunk, out, strict=True):
                if parsed.valid:
                    results[query] = (parsed.vs.decode('ascii'), str(parsed.vs_stage),
                                      parsed.fs.decode('ascii'), str(parsed.fs_stage), bytes(parsed.norm))
                else:
                    results[query] = None
        return {row: results[query] for row, query in row_queries.items()}


def load_capture(spec: CaptureSpec, parser: PipelineParser) -> Capture:
    with spec.path.open('rb') as source:
        file_stat = os.fstat(source.fileno())
        data = source.read(32 * 1024 * 1024 + 1)
    if len(data) > 32 * 1024 * 1024:
        raise ValueError('exceeds the inbox size limit')
    if hashlib.sha256(data).hexdigest() != spec.digest:
        raise ValueError('SHA-256 mismatch')
    if not data.endswith(b'\n'):
        raise ValueError('expected LF-terminated rows')
    first_nl = data.find(b'\n')
    if first_nl < 0 or data[:first_nl] not in FILTERED_HEADERS_BYTES:
        raise ValueError(f'expected filtered inbox header ({" or ".join(FILTERED_HEADERS)})')
    body_offset = first_nl + 1
    if body_offset >= len(data):
        raise ValueError('empty filtered inbox capture')
    bad_line = parser.validate_rows(data, body_offset, allow_comments=False, start_line=2)
    if bad_line:
        raise ValueError(f'line {bad_line}: invalid inbox row')
    rows = data[body_offset:-1].decode('ascii').split('\n')
    return Capture(spec.path, spec.title, spec.version, rows, file_stat)


def row_key(row: str, parsed: dict[str, ParsedPipeline | None]) -> RowKey:
    if row in parsed:
        info = parsed[row]
        if info is None:
            return ()
        return (*row.split('\t')[:-1], info[4])
    return tuple(row.split('\t'))


def stored_row(row: str, parsed: dict[str, ParsedPipeline | None], legacy_offsets: tuple[int, ...]) -> str:
    """The row as a manifest keeps it: the parser reads 1 in pso_key.sparse and sb_checked as 0, older hosts do not."""
    if parsed.get(row) is None:
        return row
    prefix, sep, hex_key = row.rpartition('\t')
    for offset in legacy_offsets:
        hex_off = 2 * offset
        if sep and hex_key[hex_off:hex_off + 2] == '01':
            hex_key = f'{hex_key[:hex_off]}00{hex_key[hex_off + 2:]}'
    return f'{prefix}{sep}{hex_key}'


def check_stages(row: str, parsed: dict[str, ParsedPipeline | None], shaders: dict[str, str]) -> str:
    kind, key, *rest = row.split('\t')
    if kind in ('R', 'M'):
        info = parsed[row]
        assert info is not None
        vertex, vs_stage, fragment, fs_stage, _ = info
        if kind == 'R' and vertex.endswith('_bgv'):
            # Compute-path geometry readers (<key>_bgv) run in the vertex slot (stage 0).
            refs = [(vertex[:-4] + '_b', 'geometry', vs_stage, '0')]
        else:
            stage = 'mesh' if kind == 'M' else 'vertex'
            refs = [(vertex, stage, vs_stage, STAGES[stage])]
        if fragment:
            refs.append((fragment, 'pixel', fs_stage, STAGES['pixel']))
        if kind == 'M' and key != '-':
            refs.append((key, 'task', '', ''))
    elif kind == 'G':
        refs = [(key + '_b', 'vertex', '', ''), (rest[0] + '_b', 'geometry', '', '')]
    else:
        refs = [(key, 'compute', '', '')]
    if any(shader not in shaders for shader, _, _, _ in refs):
        return 'missing shader'
    if any(shaders[shader] != stage or (number and number not in allowed)
           for shader, stage, number, allowed in refs):
        return 'stage mismatch'
    return ''


def optional_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def read_shader_map(profile: Game) -> dict[str, str]:
    shaders = {}
    data = optional_bytes(profile.table('shader_map.tsv')) or b''
    for line in data.decode('utf-8').splitlines():
        columns = line.split('\t', 4)
        if not line.startswith(('#', 'package')) and len(columns) >= 4:
            shaders[columns[3] + '_b'] = columns[2]
    return shaders


def covered_versions(profile: Game, registered: dict[str, dict[str, str]]) -> set[str]:
    builds = profile.builds()
    covered = profile.words('shader_versions', profile.get('package', '')) + profile.words('shader_covers', '')
    versions = set()
    for version in covered:
        if version not in builds:
            continue
        build = builds[version]
        known = registered.get(version)
        if known is not None:
            # Older derived profiles may have no display label. Recover it from the same registered modules.
            if (build | {'display': known['display']}) != known:
                continue
            versions.update((known['display'], bundle_version(known['display'])))
        versions.update((version, build['display'], bundle_version(build['display'])))
    return versions


def discover_local_profiles(games_dirs: Sequence[Path] = ()) -> dict[str, list[Path]]:
    """Index local profile folders by title ID from DM_GAMES_DIR, REGRESS_GAMES, and --games-dir.

    Supports direct profile roots (<root>/<id>/game.tsv), single build or NSP folders
    (<root>/<id>_build/profile/<id>/game.tsv or <root>/profile/<id>/game.tsv), and
    game collection directories (<root>/<game>/<id>_build/profile/<id>/game.tsv).
    """
    roots: list[Path] = list(extra_dirs())
    roots.extend(Path(p) for p in os.environ.get('REGRESS_GAMES', '').split(os.pathsep) if p)
    roots.extend(games_dirs)
    found: dict[str, list[Path]] = defaultdict(list)
    seen: dict[str, set[Path]] = defaultdict(set)

    def add_profile(folder: Path) -> None:
        if not (folder / 'game.tsv').is_file():
            return
        title = folder.name.upper()
        if not TITLE_ID.fullmatch(title):
            return
        resolved = folder.resolve()
        if resolved not in seen[title]:
            seen[title].add(resolved)
            found[title].append(resolved)

    def sorted_subdirs(parent: Path) -> list[Path]:
        try:
            with os.scandir(parent) as it:
                names = sorted(entry.name for entry in it if entry.is_dir())
        except OSError:
            return []
        return [parent / name for name in names]

    def scan_profile_root(profile_root: Path) -> None:
        for child in sorted_subdirs(profile_root):
            add_profile(child)

    def scan_build_parent(parent: Path) -> None:
        for child in sorted_subdirs(parent):
            if child.name.endswith('_build'):
                scan_profile_root(child / 'profile')

    for root in roots:
        if not root.is_dir():
            continue
        add_profile(root)
        scan_profile_root(root)
        scan_profile_root(root / 'profile')
        scan_build_parent(root)
        for child in sorted_subdirs(root):
            if not child.name.endswith('_build'):
                scan_build_parent(child)
    return found


def valid_app_title(title: str) -> bool:
    """Whether title is a Switch 1 (0100...) or Switch 2 (0400...) application/program title ID (not update +0x800 or DLC +0x1000)."""
    return bool(APP_TITLE_ID.fullmatch(title)) and (int(title, 16) & 0x1800) == 0


def load_repo_profile(directory: Path) -> Game | None:
    return Game(directory) if (directory / 'game.tsv').is_file() else None


def display_label(name: str, title: str) -> str:
    return f'{name} ({title})' if name != title else title


def validation_tables(title: str, profile: Game | None, versions: set[str],
                      local_profiles: dict[str, list[Path]] | None = None):
    repository_shaders = read_shader_map(profile) if profile is not None else {}
    registered = profile.builds() if profile is not None else {}
    tables: dict[str, tuple[dict[str, str], set[RowKey]]] = {}
    fallback_shaders: dict[str, str] = dict(repository_shaders)
    sources: list[Game] = [profile] if profile is not None else []
    profile_dir = profile.dir if profile is not None else None
    local_dirs = (local_profiles.get(title, ()) if local_profiles is not None
                  else [root / title for root in extra_dirs()])
    for folder in local_dirs:
        if (folder / 'game.tsv').is_file() and folder.resolve() != profile_dir:
            sources.append(Game(folder))
    for source in sources:
        if source.get('title_id', '').upper() != title:
            continue
        covered = covered_versions(source, registered)
        if not covered:
            continue
        shaders = repository_shaders if source is profile else read_shader_map(source)
        if not shaders:
            continue
        for key, stage in shaders.items():
            fallback_shaders.setdefault(key, stage)
        matches = (covered & versions) - tables.keys()
        if matches:
            pairs: set[RowKey] = {('G', *pair) for pair in table_pairs(source.table('geo_pairs.tsv'))}
            tables.update(dict.fromkeys(matches, (shaders, pairs)))
    return fallback_shaders, tables


def load_manifest(directory: Path) -> tuple[Path, bytes | None, str, bytes, Path | None, bytes | None]:
    path = directory / 'pso_manifest.tsv.gz'
    legacy_path = directory / 'pso_manifest.tsv'
    original = optional_bytes(path)
    remove: Path | None = None
    remove_original: bytes | None = None
    if original is not None:
        raw = gzip.decompress(original) if original.startswith(GZIP_MAGIC) else original
        seed = raw.decode('utf-8')
    else:
        legacy = optional_bytes(legacy_path)
        if legacy is not None:
            raw = gzip.decompress(legacy) if legacy.startswith(GZIP_MAGIC) else legacy
            seed = raw.decode('utf-8')
            remove, remove_original = legacy_path, legacy
        else:
            raw = HEADER.encode('utf-8')
            seed = HEADER
    return path, original, seed, raw, remove, remove_original


def iter_ordered(executor: ThreadPoolExecutor | None, func: Callable[[_T], _R],
                 items: Sequence[_T], prefetch: int = 32) -> Iterator[_R]:
    if executor is None or len(items) <= 1:
        for item in items:
            yield func(item)
        return
    it = iter(items)
    pending = deque(executor.submit(func, item) for item in islice(it, prefetch))
    try:
        while pending:
            future = pending.popleft()
            nxt = next(it, None)
            if nxt is not None:
                pending.append(executor.submit(func, nxt))
            yield future.result()
    finally:
        for future in pending:
            future.cancel()


def _try_load_capture(spec: CaptureSpec, parser: PipelineParser) -> tuple[CaptureSpec, Capture | None, str | None]:
    try:
        return spec, load_capture(spec, parser), None
    except (OSError, ValueError) as error:
        return spec, None, str(error)


def plan_profile(parser: PipelineParser, directory: Path, specs: Sequence[CaptureSpec], result: ImportPlan,
                 local_profiles: dict[str, list[Path]] | None = None,
                 executor: ThreadPoolExecutor | None = None) -> None:
    title = directory.name
    initialized = False
    profile: Game | None = None
    fallback_shaders: dict[str, str] = {}
    tables: dict[str, tuple[dict[str, str], set[RowKey]]] = {}
    path = directory / 'pso_manifest.tsv.gz'
    original: bytes | None = None
    seed = HEADER
    remove: Path | None = None
    remove_original: bytes | None = None
    seen: set[RowKey] = set()
    seen_raw: set[str] = set()
    existing_pipelines: list[str] = []
    existing_pipeline_set: set[str] = set()
    existing_parsed = True
    parsed_cache: dict[str, ParsedPipeline | None] = {}
    additions: list[str] = []
    kinds: Counter[str] = Counter()
    versions: dict[str, None] = {}

    def ensure_existing_parsed() -> None:
        nonlocal existing_parsed
        if existing_parsed:
            return
        ep = parser.parse_many(existing_pipelines, parsed_cache)
        for erow in existing_pipelines:
            ekey = row_key(erow, ep)
            if ekey:
                seen.add(ekey)
                seen_raw.add(erow)
        existing_parsed = True

    def load_one(spec: CaptureSpec) -> tuple[CaptureSpec, Capture | None, str | None]:
        return _try_load_capture(spec, parser)

    for spec, capture, error in iter_ordered(executor, load_one, specs):
        if capture is None:
            print(f'{spec.path.name}: skipped file ({error})')
            continue
        if not initialized:
            initialized = True
            profile = load_repo_profile(directory)
            fallback_shaders, tables = validation_tables(title, profile, {s.version for s in specs}, local_profiles)
            path, original, seed, raw_seed, remove, remove_original = load_manifest(directory)
            all_valid = parser.validate_rows(raw_seed, 0, allow_comments=True, start_line=1) == 0
            if all_valid:
                existing = [row for row in seed.splitlines() if row and not row.startswith('#')]
            else:
                existing = [row for row in seed.splitlines() if ROW.fullmatch(row)]
            geo_mesh = table_pairs(directory / 'geo_mesh.tsv')
            seen = {('G', *pair) for pair in geo_mesh}
            seen_raw = {f'G\t{v}\t{g}' for v, g in geo_mesh}
            for row in existing:
                if row[:2] in ('R\t', 'M\t'):
                    existing_pipelines.append(row)
                elif not row.startswith('S\t'):
                    seen.add(tuple(row.split('\t')))
                    seen_raw.add(row)
            existing_pipeline_set = set(existing_pipelines)
            existing_parsed = not existing_pipelines

        exact = tables.get(capture.version)
        shaders, pairs = exact if exact is not None else (fallback_shaders, set())
        counts: Counter[str] = Counter()
        unseen: list[str] = []
        for row in capture.rows:
            if row.startswith('S\t'):
                counts['ignored S'] += 1
            elif row in seen_raw:
                counts['duplicate'] += 1
            else:
                unseen.append(row)
        if unseen:
            parsed = parser.parse_many(unseen, parsed_cache)
            if not existing_parsed and any(
                row[:2] in ('R\t', 'M\t') and row not in existing_pipeline_set and parsed[row] is not None
                for row in unseen
            ):
                ensure_existing_parsed()
            for row in unseen:
                if row in seen_raw:
                    counts['duplicate'] += 1
                    continue
                key = row_key(row, parsed)
                if not key:
                    counts['invalid pipeline'] += 1
                elif row in existing_pipeline_set:
                    seen.add(key)
                    seen_raw.add(row)
                    counts['duplicate'] += 1
                elif key in seen:
                    seen_raw.add(row)
                    counts['duplicate'] += 1
                elif key in pairs:
                    counts['duplicate'] += 1
                elif shaders and (reason := check_stages(row, parsed, shaders)):
                    counts[reason] += 1
                elif not shaders and row.startswith('M\t') and not title.startswith('04'):
                    counts['stage mismatch'] += 1
                else:
                    stored = stored_row(row, parsed, parser.legacy_offsets)
                    seen.add(key)
                    seen_raw.add(row)
                    seen_raw.add(stored)
                    additions.append(stored + '\n')
                    kinds[row[0]] += 1
                    counts['added'] += 1
                    versions[capture.version] = None
        note = ''
        if exact is None:
            note = (' (no matching version map, using available shader map)' if shaders
                    else ' (no shader map available, client-filtered format check only)')
        summary = ', '.join(f'{count:,} {kind}' for kind, count in sorted(counts.items()))
        print(f'{capture.path.name}{note}: {summary}')
        if counts['added'] + counts['duplicate'] + counts['ignored S'] == len(capture.rows):
            result.captures_to_delete.append((capture.path, capture.file_stat))
    if not additions:
        return
    # The generated placeholder is obsolete once the manifest contains a recording.
    cleaned = ''.join(line for line in seed.splitlines(keepends=True)
                      if not line.startswith('# Provisional profile: empty until recorded on the Mac'))
    if cleaned and not cleaned.endswith('\n'):
        cleaned += '\n'
    tail = f'# Inbox captures from {", ".join(versions)}.\n' + ''.join(additions)
    if original is not None and original.startswith(GZIP_MAGIC) and cleaned == seed:
        # Append a new gzip member so existing compressed bytes stay intact for git deltas (and skip recompressing MBs).
        # All readers (host nvn_mtl.m, PrewarmUpload.swift, Python gzip) support RFC 1952 multi-member gzip streams.
        payload = original + gzip_bytes(tail)
    else:
        payload = gzip_bytes(cleaned + tail)
    name = profile.get('name', title) if profile is not None else title
    breakdown = ', '.join(f'{n:,} {kind}' for kind, n in sorted(kinds.items()))
    print(f'{display_label(name, title)}: {len(additions):,} new rows ({breakdown})')
    for row in additions:
        if row.startswith('G\t'):
            _, vertex, geometry = row.rstrip('\n').split('\t')
            print(f'  Next shader build: mesh pair {vertex} {geometry}')
    message = f'Import {len(additions):,} rows ({breakdown}) from inbox recordings of {", ".join(versions)}.'
    result.updates.append(Update(path, original, payload, name, message, remove, remove_original))


def prune_profile(parser: PipelineParser, directory: Path, local_profiles: dict[str, list[Path]],
                  result: ImportPlan) -> tuple[str, int, int]:
    title = directory.name
    profile = load_repo_profile(directory)
    path = directory / 'pso_manifest.tsv.gz'
    legacy_path = directory / 'pso_manifest.tsv'
    if not path.is_file() and not legacy_path.is_file():
        return 'no manifest', 0, 0
    shaders, _ = validation_tables(title, profile, set(), local_profiles)
    if not shaders:
        return 'no shader map', 0, 0
    path, original, seed, raw_seed, remove, remove_original = load_manifest(directory)
    lines = seed.splitlines()
    all_valid = parser.validate_rows(raw_seed, 0, allow_comments=True, start_line=1) == 0
    if all_valid:
        raw_rows = [line for line in lines if line and not line.startswith('#')]
    else:
        raw_rows = [line for line in lines if line and not line.startswith('#') and ROW.fullmatch(line)]
    parsed = parser.parse_many(raw_rows)
    seen: set[RowKey] = set()
    kept_lines: list[str] = []
    pending_inbox_header: str | None = None
    kept_count = 0
    rewritten = 0
    removed: Counter[str] = Counter()
    for line in lines:
        if not line:
            continue
        if line.startswith('#'):
            if line.startswith('# Inbox captures from '):
                pending_inbox_header = line
            else:
                pending_inbox_header = None
                kept_lines.append(line)
            continue
        if not all_valid and not ROW.fullmatch(line):
            removed['invalid row'] += 1
            continue
        if line.startswith('S\t'):
            removed['ignored S'] += 1
            continue
        key = row_key(line, parsed)
        if not key:
            removed['invalid pipeline'] += 1
            continue
        if key in seen:
            removed['duplicate'] += 1
            continue
        if reason := check_stages(line, parsed, shaders):
            removed[reason] += 1
            continue
        seen.add(key)
        if pending_inbox_header is not None:
            kept_lines.append(pending_inbox_header)
            pending_inbox_header = None
        stored = stored_row(line, parsed, parser.legacy_offsets)
        if stored != line:
            rewritten += 1
        kept_lines.append(stored)
        kept_count += 1
    removed_total = sum(removed.values())
    if removed_total == 0 and rewritten == 0 and remove is None:
        return 'clean', kept_count, 0
    content = ('\n'.join(kept_lines) + '\n') if kept_lines else HEADER
    if content == seed and remove is None:
        return 'clean', kept_count, 0
    name = profile.get('name', title) if profile is not None else title
    breakdown = ', '.join(f'{count:,} {kind}' for kind, count in sorted(removed.items()))
    detail = f' ({breakdown})' if breakdown else ''
    norm_note = f', normalized {rewritten:,}' if rewritten else ''
    print(f'{display_label(name, title)}: kept {kept_count:,}, removed {removed_total:,}{detail}{norm_note}')
    message = f'Prune {removed_total:,} rows{detail}{norm_note} against shader maps ({kept_count:,} kept).'
    result.updates.append(Update(path, original, gzip_bytes(content), name, message, remove, remove_original))
    return 'pruned', kept_count, removed_total


def _parser_cache_path() -> Path | None:
    digest = hashlib.sha256()
    digest.update(f'{sys.platform}\0{platform.machine()}\0'.encode())
    digest.update(PARSER_SOURCE.read_bytes())
    digest.update(b'\0')
    for header in sorted(NVN.rglob('*.h')):
        digest.update(header.relative_to(NVN).as_posix().encode())
        digest.update(b'\0')
        digest.update(header.read_bytes())
        digest.update(b'\0')
    suffix = '.dylib' if sys.platform == 'darwin' else '.so'
    uid = getattr(os, 'getuid', lambda: 0)()
    cache_dir = Path(tempfile.gettempdir()) / f'nxnative-prewarm-cache-{uid}'
    try:
        cache_dir.mkdir(mode=0o700, exist_ok=True)
        st = os.lstat(cache_dir)
        if not stat.S_ISDIR(st.st_mode) or (hasattr(os, 'getuid') and (st.st_uid != uid or (st.st_mode & 0o077))):
            return None
    except OSError:
        return None
    return cache_dir / f'libprewarm_skey-{digest.hexdigest()[:24]}{suffix}'


def _build_parser_lib(output: Path) -> None:
    subprocess.run(['clang', '-std=c11', '-O2', '-shared', '-fPIC', '-I', str(NVN), '-I', str(NVN / 'include'),
                    str(PARSER_SOURCE), '-o', str(output)], check=True)


def compile_parser(work: Path) -> PipelineParser:
    cached = _parser_cache_path()
    if cached is not None:
        if cached.is_file() and not cached.is_symlink():
            try:
                return PipelineParser(cached)
            except OSError:
                cached.unlink(missing_ok=True)
        temp = cached.with_name(f'.{cached.name}.{os.getpid()}.tmp')
        try:
            _build_parser_lib(temp)
            temp.replace(cached)
            return PipelineParser(cached)
        except OSError:
            temp.unlink(missing_ok=True)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    suffix = '.dylib' if sys.platform == 'darwin' else '.so'
    lib_path = work / f'libprewarm_skey{suffix}'
    _build_parser_lib(lib_path)
    return PipelineParser(lib_path)


def plan(folder: Path, games_dirs: Sequence[Path] = ()) -> ImportPlan:
    entries: list[tuple[int, str, Path]] = []
    with os.scandir(folder) as it:
        for entry in it:
            if entry.name.endswith('.tsv') and entry.is_file():
                entries.append((entry.stat().st_mtime_ns, entry.name, Path(entry.path)))
    entries.sort()
    if not entries:
        raise ValueError(f'{folder}: no TSV files')

    grouped: dict[str, list[CaptureSpec]] = defaultdict(list)
    invalid_title_specs: list[CaptureSpec] = []
    valid_title_cache: dict[str, bool] = {}
    for _, name, path in entries:
        match = FILENAME.fullmatch(name)
        if not match:
            print(f'{name}: skipped file (expected an inbox filename with title, version and SHA-256)')
            continue
        title, version, digest = match.groups()
        spec = CaptureSpec(path, title, version, digest)
        is_valid = valid_title_cache.get(title)
        if is_valid is None:
            is_valid = (GAMES / title / 'game.tsv').is_file() or valid_app_title(title)
            valid_title_cache[title] = is_valid
        if is_valid:
            grouped[title].append(spec)
        else:
            invalid_title_specs.append(spec)

    result = ImportPlan()
    if not grouped and not invalid_title_specs:
        return result

    local_profiles = discover_local_profiles(games_dirs) if grouped else {}
    workers = min(8, os.cpu_count() or 4)
    with TemporaryDirectory(prefix='nxnative-prewarm-') as work, ThreadPoolExecutor(max_workers=workers) as executor:
        parser = compile_parser(Path(work))

        def load_one(spec: CaptureSpec) -> tuple[CaptureSpec, Capture | None, str | None]:
            return _try_load_capture(spec, parser)

        for spec, capture, error in iter_ordered(executor, load_one, invalid_title_specs):
            if capture is None:
                print(f'{spec.path.name}: skipped file ({error})')
            else:
                print(f'{spec.path.name}: skipped {len(capture.rows):,} rows (invalid application title ID)')
        for title, specs in grouped.items():
            plan_profile(parser, GAMES / title, specs, result, local_profiles, executor)
    return result


def plan_prune(games_dirs: Sequence[Path] = (), only_games: set[str] | None = None) -> ImportPlan:
    directories = sorted(
        d for d in GAMES.iterdir()
        if d.is_dir() and TITLE_ID.fullmatch(d.name)
        and ((d / 'game.tsv').is_file() or (d / 'pso_manifest.tsv.gz').is_file() or (d / 'pso_manifest.tsv').is_file())
        and (only_games is None or d.name.upper() in only_games)
    )
    if only_games:
        missing = sorted(only_games - {d.name.upper() for d in directories})
        if missing:
            raise ValueError(f'unknown game profile(s): {", ".join(missing)}')
    local_profiles = discover_local_profiles(games_dirs)
    result = ImportPlan()
    checked = clean = skipped_no_map = total_kept = total_removed = 0
    with TemporaryDirectory(prefix='nxnative-prewarm-') as work:
        parser = compile_parser(Path(work))
        for directory in directories:
            status, kept, removed = prune_profile(parser, directory, local_profiles, result)
            if status == 'no manifest':
                continue
            if status == 'no shader map':
                skipped_no_map += 1
                continue
            checked += 1
            total_kept += kept
            total_removed += removed
            if status == 'clean':
                clean += 1
    print(f'Prune audit: checked {checked:,} manifest(s) ({len(result.updates):,} changed, {clean:,} clean, '
          f'{skipped_no_map:,} skipped without a shader map); kept {total_kept:,} rows, removed {total_removed:,}.')
    return result


def apply(updates: list[Update]) -> None:
    for update in updates:
        parent = update.path.parent
        if (parent.is_symlink() or (parent.exists() and not parent.is_dir())
                or update.path.is_symlink() or optional_bytes(update.path) != update.original):
            raise ValueError(f'{update.path}: changed during the audit, run the import again')
        if update.remove is not None and (update.remove.is_symlink() or optional_bytes(update.remove) != update.remove_original):
            raise ValueError(f'{update.remove}: changed during the audit, run the import again')
    for update in updates:
        update.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=update.path.parent, delete=False) as out:
            temporary = Path(out.name)
            try:
                out.write(update.content)
                out.close()
                mode_src = update.path if update.original is not None else update.remove
                temporary.chmod(mode_src.stat().st_mode & 0o777 if mode_src is not None else 0o644)
                temporary.replace(update.path)
            finally:
                temporary.unlink(missing_ok=True)
        if update.remove is not None:
            update.remove.unlink(missing_ok=True)


def delete_captures(captures: list[tuple[Path, os.stat_result]]) -> None:
    deleted = 0
    for path, original in captures:
        try:
            current = path.stat()
            if (not os.path.samestat(current, original) or current.st_size != original.st_size
                    or current.st_mtime_ns != original.st_mtime_ns):
                print(f'{path.name}: kept capture (file changed during the import)')
                continue
            path.unlink()
        except FileNotFoundError:
            continue
        deleted += 1
    if deleted:
        print(f'Deleted {deleted:,} inbox capture(s).')


def git(*args: str, capture: bool = False) -> str:
    return subprocess.run(['git', *args], cwd=REPO, text=True, check=True,
                          stdout=subprocess.PIPE if capture else None).stdout or ''


def prepare_main() -> str:
    if git('status', '--porcelain', '--untracked-files=normal', capture=True):
        raise ValueError('--push needs a clean worktree')
    git('fetch', 'origin', 'main')
    if git('log', '--format=%h', 'origin/main..HEAD', capture=True):
        raise ValueError('--push would include local commits that are outside this import')
    git(*IDENTITY, 'rebase', '--no-autostash', 'origin/main')
    return git('rev-parse', 'HEAD', capture=True).strip()


def push(plan: ImportPlan, base: str, prune: bool = False) -> None:
    paths = [update.path.relative_to(REPO).as_posix() for update in plan.updates]
    paths.extend(update.remove.relative_to(REPO).as_posix() for update in plan.updates if update.remove is not None)
    for update in plan.updates:
        if update.path.read_bytes() != update.content or (update.remove is not None and update.remove.exists()):
            raise ValueError(f'{update.path.relative_to(REPO)}: changed after the import')
    if len(plan.updates) == 1:
        update = plan.updates[0]
        verb, infinitive = ('prunes', 'prune') if prune else ('adds', 'add')
        title = update.path.parent.name
        subject = f'game/{title}: {infinitive} prewarm seeds'
        if update.name != title:
            named = f'game: {update.name} {verb} prewarm seeds'
            if len(named) <= 72:
                subject = named
        message = update.message
    else:
        subject = 'tools/prewarm: prune prewarm seed lists' if prune else 'tools/prewarm: import inbox seed lists'
        message = '\n\n'.join(f'{display_label(update.name, update.path.parent.name)}\n{update.message}' for update in plan.updates)
    git('add', '-A', '--', *paths)
    git('diff', '--cached', '--check', '--', *paths)
    git(*IDENTITY, 'commit', '--only', '-m', subject, '-m', message, '--', *paths)
    git('fetch', 'origin', 'main')
    inputs = ['dm/gfx/nvn/nvn_pso_skey.h', 'dm/gfx/nvn/nvn_pso_ds.h', 'dm/gfx/nvn/nvn_obj.h',
              str(PARSER_SOURCE.relative_to(REPO)), str((SHADER_TOOLS / 'dmsh_chain.py').relative_to(REPO))]
    titles = {update.path.parent.name for update in plan.updates}
    titles.update(path.name.split('--', 1)[0] for path, _ in plan.captures_to_delete)
    for title in sorted(titles):
        directory = GAMES.relative_to(REPO) / title
        inputs.extend(str(directory / name) for name in ('game.tsv', 'shader_map.tsv', 'pso_manifest.tsv', 'pso_manifest.tsv.gz', *GEOMETRY_TABLES))
    if git('diff', '--name-only', base, 'origin/main', '--', *inputs, capture=True):
        raise ValueError('origin/main changed import inputs during the run. The local commit needs a fresh audit before pushing')
    git(*IDENTITY, 'rebase', '--no-autostash', 'origin/main')
    change = 'origin/main..HEAD'
    changed = git('diff', '--name-only', change, capture=True).splitlines()
    commits = git('rev-list', '--count', change, capture=True).strip()
    if (sorted(changed) != sorted(paths) or commits != '1'
            or any(update.path.read_bytes() != update.content or (update.remove is not None and update.remove.exists()) for update in plan.updates)):
        raise ValueError('the commit to push differs from this import')
    git('diff', '--check', change)
    # All manifests share the 19-byte basename pso_manifest.tsv.gz (> Git's 16-byte v1 name-hash tail),
    # so default pack-objects collides preferred bases and sends ~N-1 manifests undelta'd.
    git('-c', 'pack.usePathWalk=true', 'push', 'origin', 'HEAD:main')


MACNATIVE_URL = 'https://github.com/ly05010419/MacNativeGames.git'
PACKED_KEY = re.compile(r'^([0-9a-f_-]{0,80}):([0-9a-f_-]{0,80}):((?:[0-9a-f]{2}|z[0-9a-f]+\.)*)$')
MACNATIVE_KEY_SIZE = 544  # MacNativeGames pso_skey: 80-byte names, 344-byte state after a 38-byte header
MACNATIVE_STATE = 344
MACNATIVE_A2C = 68


def unpack_macnative_key(text: str) -> str:
    """A packed MacNativeGames pipeline key as hex, anything else unchanged."""
    match = PACKED_KEY.match(text)
    if not match:
        return text
    vertex, fragment, rest = match.groups()
    key = (vertex.encode().hex().ljust(160, '0') + fragment.encode().hex().ljust(160, '0')
           + re.sub(r'z([0-9a-f]+)\.', lambda run: '00' * int(run.group(1), 16), rest))
    return key if len(key) == 2 * MACNATIVE_KEY_SIZE else text


def macnative_short_name(raw: bytes) -> bytes:
    """A variant name as the first 16 hex chars plus `_b`, NUL-padded to 24 bytes."""
    name = raw.split(b'\0')[0].decode('ascii', 'replace').partition('-')[0]
    return (name[:16] + '_b').encode().ljust(24, b'\0') if name else bytes(24)


def convert_macnative_key(hex_key: str) -> str | None:
    """One 544-byte MacNativeGames key as the 432-byte pso_skey hex, or None when a2c has extra bits."""
    if len(hex_key) != 2 * MACNATIVE_KEY_SIZE:
        return None
    raw = bytes.fromhex(hex_key)
    state = raw[200:]
    if int.from_bytes(state[MACNATIVE_A2C:MACNATIVE_A2C + 4], 'little') & ~1:
        return None
    return (macnative_short_name(raw[:80]) + macnative_short_name(raw[80:160])
            + raw[160:198] + b'\0\0' + state[:MACNATIVE_STATE]).hex()


def convert_macnative_rows(path: Path) -> tuple[list[str], Counter[str]]:
    """Render pipeline rows of a MacNativeGames shader_list.tsv, converted and deduplicated in file order."""
    rows: list[str] = []
    seen: set[str] = set()
    counts: Counter[str] = Counter()
    for line in path.read_text().splitlines():
        fields = line.split('\t')
        if not line or line.startswith('#') or fields[0] != 'R' or len(fields) < 2:
            continue
        converted = convert_macnative_key(unpack_macnative_key(fields[1]))
        if converted is None:
            counts['skipped'] += 1
        elif f'R\t{converted}' in seen:
            counts['duplicate'] += 1
        else:
            seen.add(f'R\t{converted}')
            rows.append(f'R\t{converted}')
            counts['converted'] += 1
    return rows, counts


def macnative_title(folder: Path) -> str | None:
    """The title ID a MacNativeGames game folder names, from its README, build script or TITLE assignment."""
    candidates = [folder / 'README.md', folder / 'build.py']
    candidates.extend(sorted(folder.rglob('*.py')))
    assignment = re.compile(r"^[A-Z_]*TITLE[A-Z_]*\s*=\s*['\"]([0-9A-Fa-f]{16})['\"]", re.M)
    for candidate in candidates:
        if not candidate.is_file():
            continue
        text = candidate.read_text(errors='ignore')
        match = assignment.search(text) if candidate.suffix == '.py' else None
        if match and valid_app_title(match.group(1).upper()):
            return match.group(1).upper()
        for found in re.findall(r'[0-9A-Fa-f]{16}', text):
            if valid_app_title(found.upper()):
                return found.upper()
    return None


def fetch_macnative(source: Path | str, work: Path) -> Path:
    """A local MacNativeGames checkout, or a shallow clone of the URL under work."""
    if isinstance(source, Path) and (source / 'games').is_dir():
        return source
    clone = work / 'MacNativeGames'
    subprocess.run(['git', 'clone', '--depth', '1', str(source), str(clone)], check=True)
    if not (clone / 'games').is_dir():
        raise ValueError(f'{source}: no games/ folder')
    return clone


def plan_macnative(source: Path | str, only_games: set[str] | None, games_dirs: Sequence[Path], write: bool) -> ImportPlan:
    """Convert MacNativeGames render rows into filtered inbox captures and plan them as usual."""
    with TemporaryDirectory(prefix='nxnative-macnative-') as work_name:
        work = Path(work_name)
        root = fetch_macnative(source, work)
        inbox = work / 'inbox'
        inbox.mkdir()
        for folder in sorted(root.glob('games/*/assets')):
            if not (folder / 'shader_list.tsv').is_file():
                continue
            title = macnative_title(folder.parent)
            if title is None or (only_games is not None and title not in only_games):
                continue
            rows, counts = convert_macnative_rows(folder / 'shader_list.tsv')
            print(f'{folder.parent.name} ({title}): {counts["converted"]:,} converted, '
                  f'{counts["duplicate"]:,} duplicate, {counts["skipped"]:,} skipped')
            # Split past the inbox size limit; the chunk number only names the capture.
            for chunk, start in enumerate(range(0, len(rows), 16384)):
                chunk_data = ('# prewarm-filtered-v2\n' + '\n'.join(rows[start:start + 16384]) + '\n').encode()
                (inbox / f'{title}--1.0.{chunk}--{hashlib.sha256(chunk_data).hexdigest()}.tsv').write_bytes(chunk_data)
        if not any(inbox.iterdir()):
            raise ValueError(f'{source}: no shader_list.tsv for the requested games')
        result = plan(inbox, games_dirs)
        if result.updates:
            if write:
                apply(result.updates)
                print(f'Updated {len(result.updates)} manifest(s).', flush=True)
                delete_captures(result.captures_to_delete)
            else:
                print(f'Preview: {len(result.updates)} manifest(s) would change.')
        else:
            print('No manifest updates.')
        return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', nargs='?', type=Path, help='folder containing downloaded inbox TSVs (omitted with --prune)')
    parser.add_argument('--prune', action='store_true',
                        help='audit existing repository pso_manifest.tsv(.gz) files against available shader maps')
    parser.add_argument('--games-dir', action='append', type=Path, default=[],
                        help='game build or profile root to search for shader_map.tsv (repeatable; also reads DM_GAMES_DIR and REGRESS_GAMES)')
    parser.add_argument('--macnative', type=Path, default=None,
                        help=f'import render rows from a MacNativeGames checkout or URL (default {MACNATIVE_URL}); preview by default, write with --apply')
    parser.add_argument('--games', help='comma-separated title IDs to check with --prune or --macnative')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--apply', action='store_true', help='update local manifests and clean up the inbox')
    modes.add_argument('--push', action='store_true', help='push all manifest updates to GitHub main in one commit, then clean up the inbox')
    args = parser.parse_args()
    if args.prune:
        if args.folder is not None:
            parser.error('folder cannot be passed with --prune')
        if args.macnative is not None:
            parser.error('--macnative cannot be passed with --prune')
    elif args.macnative is not None:
        if args.folder is not None:
            parser.error('folder cannot be passed with --macnative')
        if args.push:
            parser.error('--macnative does not support --push')
    else:
        if args.folder is None:
            parser.error('the following arguments are required: folder')
        if args.games:
            parser.error('--games requires --prune or --macnative')
        folder = args.folder.resolve()
        if not folder.is_dir():
            parser.error(f'not a folder: {folder}')
    only_games = {part.strip().upper() for part in args.games.split(',') if part.strip()} if args.games else None
    games_dirs = [path.resolve() for path in args.games_dir]
    try:
        if args.macnative is not None:
            plan_macnative(args.macnative, only_games, games_dirs, args.apply)
            return 0
        base = prepare_main() if args.push else None
        result = plan_prune(games_dirs, only_games) if args.prune else plan(folder, games_dirs)
        write = args.apply or args.push
        if not result.updates:
            print('No manifest updates.')
        elif write:
            apply(result.updates)
            print(f'Updated {len(result.updates)} manifest(s).', flush=True)
            if base is not None:
                push(result, base, prune=args.prune)
        else:
            print(f'Preview: {len(result.updates)} manifest(s) would change.')
        if write:
            delete_captures(result.captures_to_delete)
        elif result.captures_to_delete:
            print(f'Preview: {len(result.captures_to_delete):,} inbox capture(s) would be deleted.')
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'[RED] {parser.prog}: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
