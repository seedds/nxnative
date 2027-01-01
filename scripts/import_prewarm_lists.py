#!/usr/bin/env python3
"""Preview matching pipelines from local nxnative prewarm lists."""

import argparse
from collections import Counter, defaultdict
from collections.abc import Generator, Iterator
from contextlib import ExitStack, closing
import gzip
from itertools import islice
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import zlib

import merge_prewarm_seeds as seeds

LIMIT = 128 * 1024 * 1024
LINE_LIMIT = 4096
PREFIX = '# switch2mac shared shader list'
SHARED = re.compile(rf'{PREFIX}\tgame=([A-F0-9]{{16}})\tengine=nxnative-[0-9a-f]{{12}}')
# Older manifests recorded geometry kernels and their vertex readers as standalone libraries.
GEOMETRY_LIBRARY = re.compile(rf'S\t{seeds.HASH}_bg[v0-4]\t[0-7]')


def read_list(path: Path) -> Generator[str, None, None]:
    if not path.is_file() or not path.name.endswith(('.tsv', '.tsv.gz')):
        raise ValueError(f'{path}: expected a TSV or gzipped TSV file')
    if path.stat().st_size > LIMIT:
        raise ValueError(f'{path}: list exceeds 128 MiB')
    with path.open('rb') as source, ExitStack() as stack:
        stream = stack.enter_context(gzip.GzipFile(fileobj=source)) if source.peek(2).startswith(seeds.GZIP_MAGIC) else source
        total = 0
        while line := stream.readline(LINE_LIMIT + 1):
            total += len(line)
            if total > LIMIT:
                raise ValueError(f'{path}: expanded list exceeds 128 MiB')
            if len(line) > LINE_LIMIT or b'\0' in line:
                raise ValueError(f'{path}: expected short text rows')
            yield line.decode('utf-8').removesuffix('\n').removesuffix('\r')


def list_title(path: Path, first: str) -> str:
    native = (path.name in ('pso_manifest.tsv', 'pso_manifest.tsv.gz')
              and path.parts[-4:-2] == ('dm', 'games') and seeds.TITLE_ID.fullmatch(path.parent.name))
    if first.startswith(PREFIX):
        match = SHARED.fullmatch(first)
        if not match or (native and match[1] != path.parent.name):
            raise ValueError(f'{path}: unsupported engine or conflicting title ID')
        return match[1]
    if native:
        return path.parent.name
    raise ValueError(f'{path}: expected an nxnative shared list header or dm/games/<id>/pso_manifest.tsv[.gz]')


def rows(path: Path, title: str) -> Iterator[str]:
    for n, line in enumerate(read_list(path), 1):
        if n == 1 and list_title(path, line) != title:
            raise ValueError(f'{path}: title changed during import')
        if n > 1 and line.startswith(PREFIX):
            raise ValueError(f'{path}:{n}: unexpected second list header')
        if not line or line.startswith('#'):
            continue
        if not seeds.ROW.fullmatch(line) and not GEOMETRY_LIBRARY.fullmatch(line):
            raise ValueError(f'{path}:{n}: invalid prewarm row')
        yield line


def plan_game(title: str, paths: list[Path], local: list[Path], parser: seeds.PipelineParser) -> seeds.Update | None:
    directory = seeds.GAMES / title
    profile = seeds.load_repo_profile(directory)
    if profile is None:
        print(f'{title}: skipped {len(paths)} list(s) without a registered profile')
        return None
    registered = profile.builds()
    maps = []
    for folder in dict.fromkeys([directory, *local]):
        game = seeds.Game(folder)
        if game.get('title_id', '').upper() == title and seeds.covered_versions(game, registered, registered_only=True):
            if shaders := seeds.read_shader_map(game):
                maps.append(shaders)

    target, original, seed, raw, remove, previous = seeds.load_manifest(directory)
    del raw
    seen: set[seeds.RowKey] = set()
    existing = (line for line in seed.splitlines() if line.startswith(('R\t', 'M\t', 'C\t')) and seeds.ROW.fullmatch(line))
    while batch := list(islice(existing, seeds.PARSE_BATCH_SIZE)):
        parsed = parser.parse_many(batch)
        seen.update(key for line in batch if (key := seeds.row_key(line, parsed)))
    additions = []
    for path in paths:
        counts: Counter[str] = Counter()
        source = rows(path, title)
        while batch := list(islice(source, seeds.PARSE_BATCH_SIZE)):
            parsed = parser.parse_many(batch)
            for row in batch:
                if row.startswith(('S\t', 'G\t')):
                    counts[f'ignored {row[0]}'] += 1
                    continue
                key = seeds.row_key(row, parsed)
                if not key:
                    counts['invalid pipeline'] += 1
                elif key in seen:
                    counts['duplicate'] += 1
                elif not maps:
                    counts['unverified (no shader map)'] += 1
                else:
                    # A vertex in one build and a fragment in another cannot verify a pipeline.
                    reasons = {seeds.check_stages(row, parsed, shaders) for shaders in maps}
                    if '' not in reasons:
                        counts['stage mismatch' if 'stage mismatch' in reasons else 'missing shader'] += 1
                        continue
                    seen.add(key)
                    additions.append(seeds.stored_row(row, parsed, parser.legacy_offsets) + '\n')
                    counts[f'new {row[0]}'] += 1
        summary = ', '.join(f'{n:,} {kind}' for kind, n in sorted(counts.items()))
        print(f'{title} {path.name}: {summary or "empty list"}')
    if not additions:
        return None
    payload = seeds.append_manifest(original, seed, '# Shared prewarm lists.\n' + ''.join(additions))
    return seeds.Update(target, original, payload, profile.get('name', title),
                        f'Import {len(additions):,} shared pipelines.', remove, previous)


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('lists', type=Path, nargs='+', help='nxnative shared lists or dm/games/<id>/pso_manifest.tsv[.gz]')
    cli.add_argument('--games-dir', type=Path, action='append', default=[], help='local game builds or profiles (repeatable)')
    cli.add_argument('--apply', action='store_true', help='write the proposed changes locally')
    args = cli.parse_args()
    try:
        grouped: dict[str, list[Path]] = defaultdict(list)
        for path in dict.fromkeys(args.lists):
            with closing(read_list(path)) as source:
                title = list_title(path, next(source, ''))
            grouped[title].append(path)
        profiles = seeds.discover_local_profiles(args.games_dir)
        updates = []
        with TemporaryDirectory() as work:
            parser = seeds.compile_parser(Path(work))
            for title, paths in grouped.items():
                update = plan_game(title, paths, profiles.get(title, []), parser)
                if update:
                    for dst in (update.path, update.remove):
                        if dst and dst.exists() and any(dst.samefile(src) for src in args.lists):
                            raise ValueError(f'{dst}: a source list would be changed')
                    updates.append(update)
        if not updates:
            print('No manifest updates.')
        elif args.apply:
            seeds.apply(updates)
            print(f'Updated {len(updates)} manifest(s).')
        else:
            print(f'Preview only. Use --apply to update {len(updates)} manifest(s).')
    except (OSError, EOFError, zlib.error, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f'[RED] {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
