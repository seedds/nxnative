#!/usr/bin/env python3
"""Audit a downloaded prewarm inbox, import seeds, and clean up processed captures."""

import argparse
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
import gzip
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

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
IDENTITY = ('-c', 'user.name=seedds', '-c', 'user.email=seedds@gmail.com')
GEOMETRY_TABLES = ('geo_pairs.tsv', 'geo_mesh.tsv')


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


def load_capture(path: Path) -> Capture:
    match = FILENAME.fullmatch(path.name)
    if not match:
        raise ValueError('expected an inbox filename with title, version and SHA-256')
    title, version, digest = match.groups()
    with path.open('rb') as source:
        file_stat = os.fstat(source.fileno())
        data = source.read(32 * 1024 * 1024 + 1)
    if len(data) > 32 * 1024 * 1024:
        raise ValueError('exceeds the inbox size limit')
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('SHA-256 mismatch')
    if not data.endswith(b'\n'):
        raise ValueError('expected LF-terminated rows')
    lines = data.decode('ascii')[:-1].split('\n')
    if not lines or lines[0] not in FILTERED_HEADERS:
        raise ValueError(f'expected filtered inbox header ({" or ".join(FILTERED_HEADERS)})')
    rows = lines[1:]
    if not rows:
        raise ValueError('empty filtered inbox capture')
    for number, row in enumerate(rows, 2):
        if not ROW.fullmatch(row):
            raise ValueError(f'line {number}: invalid inbox row')
    return Capture(path, title, version, rows, file_stat)


def parse_pipelines(parser: Path, rows: list[str]) -> dict[str, list[str]]:
    # A mesh pipeline's task key is separate from the state the native parser normalizes.
    queries = {row: row[0] + '\t' + row.rsplit('\t', 1)[1] for row in rows if row[:2] in ('R\t', 'M\t')}
    if not queries:
        return {}
    output = subprocess.run([parser], input=''.join(query + '\n' for query in queries.values()),
                            text=True, stdout=subprocess.PIPE, check=True)
    return {row: parsed.split('\t') for row, parsed in zip(queries, output.stdout.splitlines(), strict=True)}


def row_key(row: str, parsed: dict[str, list[str]]) -> tuple[str, ...]:
    fields = row.split('\t')
    if row in parsed:
        return (*fields[:-1], parsed[row][-1]) if parsed[row] != ['-'] else ()
    return tuple(fields)


def check_stages(row: str, parsed: dict[str, list[str]], shaders: dict[str, str]) -> str:
    kind, key, *rest = row.split('\t')
    if kind in ('R', 'M'):
        vertex, vs_stage, fragment, fs_stage, _ = parsed[row]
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

    def scan_profile_root(profile_root: Path) -> None:
        if not profile_root.is_dir():
            return
        try:
            entries = sorted(profile_root.iterdir())
        except OSError:
            return
        for child in entries:
            if child.is_dir():
                add_profile(child)

    def scan_build_parent(parent: Path) -> None:
        if not parent.is_dir():
            return
        try:
            entries = sorted(parent.iterdir())
        except OSError:
            return
        for child in entries:
            if not child.is_dir():
                continue
            if child.name.endswith('_build'):
                scan_profile_root(child / 'profile')

    for root in roots:
        if not root.is_dir():
            continue
        add_profile(root)
        scan_profile_root(root)
        scan_profile_root(root / 'profile')
        scan_build_parent(root)
        try:
            children = sorted(root.iterdir())
        except OSError:
            continue
        for child in children:
            if child.is_dir() and not child.name.endswith('_build'):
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
    tables: dict[str, tuple[dict[str, str], set[tuple[str, ...]]]] = {}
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
            pairs = {('G', *pair) for pair in table_pairs(source.table('geo_pairs.tsv'))}
            tables.update(dict.fromkeys(matches, (shaders, pairs)))
    return fallback_shaders, tables


def load_manifest(directory: Path) -> tuple[Path, bytes | None, str, Path | None, bytes | None]:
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
            seed = HEADER
    return path, original, seed, remove, remove_original


def plan_profile(parser: Path, directory: Path, captures: list[Capture], result: ImportPlan,
                 local_profiles: dict[str, list[Path]] | None = None) -> None:
    title = directory.name
    profile = load_repo_profile(directory)
    fallback_shaders, tables = validation_tables(title, profile, {capture.version for capture in captures}, local_profiles)
    path, original, seed, remove, remove_original = load_manifest(directory)
    existing = [row for row in seed.splitlines() if ROW.fullmatch(row)]
    parsed = parse_pipelines(parser, existing)
    seen = {row_key(row, parsed) for row in existing}
    seen.update(('G', *pair) for pair in table_pairs(directory / 'geo_mesh.tsv'))
    additions = []
    kinds: Counter[str] = Counter()
    versions: dict[str, None] = {}
    for capture in captures:
        exact = tables.get(capture.version)
        shaders, pairs = exact if exact is not None else (fallback_shaders, set())
        parsed = parse_pipelines(parser, capture.rows)
        counts: Counter[str] = Counter()
        for row in capture.rows:
            if row.startswith('S\t'):
                counts['ignored S'] += 1
                continue
            key = row_key(row, parsed)
            if not key:
                counts['invalid pipeline'] += 1
            elif key in seen or key in pairs:
                counts['duplicate'] += 1
            elif shaders and (reason := check_stages(row, parsed, shaders)):
                counts[reason] += 1
            elif not shaders and row.startswith('M\t') and not title.startswith('04'):
                counts['stage mismatch'] += 1
            else:
                seen.add(key)
                additions.append(row + '\n')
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
    seed = ''.join(line for line in seed.splitlines(keepends=True)
                   if not line.startswith('# Provisional profile: empty until recorded on the Mac'))
    if seed and not seed.endswith('\n'):
        seed += '\n'
    content = seed + f'# Inbox captures from {", ".join(versions)}.\n' + ''.join(additions)
    name = profile.get('name', title) if profile is not None else title
    breakdown = ', '.join(f'{n:,} {kind}' for kind, n in sorted(kinds.items()))
    print(f'{display_label(name, title)}: {len(additions):,} new rows ({breakdown})')
    for row in additions:
        if row.startswith('G\t'):
            _, vertex, geometry = row.rstrip('\n').split('\t')
            print(f'  Next shader build: mesh pair {vertex} {geometry}')
    message = f'Import {len(additions):,} rows ({breakdown}) from inbox recordings of {", ".join(versions)}.'
    result.updates.append(Update(path, original, gzip_bytes(content), name, message, remove, remove_original))


def prune_profile(parser: Path, directory: Path, local_profiles: dict[str, list[Path]],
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
    path, original, seed, remove, remove_original = load_manifest(directory)
    lines = seed.splitlines()
    raw_rows = [line for line in lines if line and not line.startswith('#') and ROW.fullmatch(line)]
    parsed = parse_pipelines(parser, raw_rows)
    seen: set[tuple[str, ...]] = set()
    kept_lines: list[str] = []
    pending_inbox_header: str | None = None
    kept_count = 0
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
        if not ROW.fullmatch(line):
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
        kept_lines.append(line)
        kept_count += 1
    removed_total = sum(removed.values())
    if removed_total == 0 and remove is None:
        return 'clean', kept_count, 0
    content = ('\n'.join(kept_lines) + '\n') if kept_lines else HEADER
    if content == seed and remove is None:
        return 'clean', kept_count, 0
    name = profile.get('name', title) if profile is not None else title
    breakdown = ', '.join(f'{count:,} {kind}' for kind, count in sorted(removed.items()))
    detail = f' ({breakdown})' if breakdown else ''
    print(f'{display_label(name, title)}: kept {kept_count:,}, removed {removed_total:,}{detail}')
    message = f'Prune {removed_total:,} rows{detail} against shader maps ({kept_count:,} kept).'
    result.updates.append(Update(path, original, gzip_bytes(content), name, message, remove, remove_original))
    return 'pruned', kept_count, removed_total


def compile_parser(work: Path) -> Path:
    parser = work / 'prewarm_skey'
    subprocess.run(['clang', '-std=c11', '-I', NVN, '-I', NVN / 'include',
                    PARSER_SOURCE, '-o', parser], check=True)
    return parser


def plan(folder: Path, games_dirs: Sequence[Path] = ()) -> ImportPlan:
    captures: dict[str, list[Capture]] = defaultdict(list)
    files = sorted((p for p in folder.glob('*.tsv') if p.is_file()), key=lambda p: (p.stat().st_mtime_ns, p.name))
    if not files:
        raise ValueError(f'{folder}: no TSV files')
    for path in files:
        try:
            capture = load_capture(path)
        except (OSError, ValueError) as error:
            print(f'{path.name}: skipped file ({error})')
            continue
        if (GAMES / capture.title / 'game.tsv').is_file() or valid_app_title(capture.title):
            captures[capture.title].append(capture)
        else:
            print(f'{path.name}: skipped {len(capture.rows):,} rows (invalid application title ID)')
    result = ImportPlan()
    if captures:
        local_profiles = discover_local_profiles(games_dirs)
        with TemporaryDirectory(prefix='nxnative-prewarm-') as work:
            parser = compile_parser(Path(work))
            for title, sources in captures.items():
                plan_profile(parser, GAMES / title, sources, result, local_profiles)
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
    git('push', 'origin', 'HEAD:main')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', nargs='?', type=Path, help='folder containing downloaded inbox TSVs (omitted with --prune)')
    parser.add_argument('--prune', action='store_true',
                        help='audit existing repository pso_manifest.tsv(.gz) files against available shader maps')
    parser.add_argument('--games-dir', action='append', type=Path, default=[],
                        help='game build or profile root to search for shader_map.tsv (repeatable; also reads DM_GAMES_DIR and REGRESS_GAMES)')
    parser.add_argument('--games', help='comma-separated title IDs to check with --prune')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--apply', action='store_true', help='update local manifests and clean up the inbox')
    modes.add_argument('--push', action='store_true', help='push all manifest updates to GitHub main in one commit, then clean up the inbox')
    args = parser.parse_args()
    if args.prune:
        if args.folder is not None:
            parser.error('folder cannot be passed with --prune')
    else:
        if args.folder is None:
            parser.error('the following arguments are required: folder')
        if args.games:
            parser.error('--games requires --prune')
        folder = args.folder.resolve()
        if not folder.is_dir():
            parser.error(f'not a folder: {folder}')
    only_games = {part.strip().upper() for part in args.games.split(',') if part.strip()} if args.games else None
    games_dirs = [path.resolve() for path in args.games_dir]
    try:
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
