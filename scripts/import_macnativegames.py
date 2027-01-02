#!/usr/bin/env python3
"""Preview MacNativeGames render pipelines for selected nxnative prewarm lists."""

import argparse
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
import hashlib
from http.client import HTTPException
from itertools import islice
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen

import merge_prewarm_seeds as seeds
from nvdisasm_shader import records
from shader_binary import NVN2_KEY_CTL, nvn2_ctl

# MacNativeGames games/<folder> to nxnative program ID. The two Zelda editions run program 1.
TITLES = {
    'acnh': '01006F8002326000',
    'ark': '0100D4A00B284000',
    'botw': '01007EF00011E000',
    'botw2': '04007EF00011E001',
    'cp77': '0400DDB020648000',
    'dkb': '040074A01BF12000',
    'dread': '010093801237C000',
    'eow': '01008CF01BAAC000',
    'fefw': '04007EF01F8AE000',
    'jamboree': '0100965017338000',
    'kirby': '01004D300C5AE000',
    'mk8dx': '0100152000022000',
    'mvdk': '0100B99019412000',
    'odyssey': '0100000000010000',
    'oot': '0400486024DEC000',
    'pla': '01001F5010DFA000',
    'pokopia': '0400A3A01EE4C000',
    'splr': '0400380020056000',
    'ssbu': '01006A800016E000',
    'tmnt': '0100FE701475A000',
    'totk': '0100F2C0115B6000',
    'totk2': '0400F2C0115B6001',
    'wonder': '010015100B514000',
}
REPOSITORY = 'https://raw.githubusercontent.com/ly05010419/MacNativeGames'
MAX_LIST = 64 * 1024 * 1024
VARIANT = re.compile(rb'[0-9a-f]{64}(?:-[0-9a-f]{12})?_b')
HEX = re.compile(rb'[0-9a-f]*')
# MacNativeGames' pso_skey starts with two char[80] names. The remaining bytes
# match our oldest on-disk layout (two char[24] names plus 384 bytes of state).
STATE_SIZE = 384
KEY_SIZE = 2 * 24 + STATE_SIZE
A2C = 108  # byte offset within that shared state, after the write mask
NVN2_RULE = b'nvn2-ctl48-zero-08-20-30'


@dataclass
class Shader:
    key: bytes
    builds: set[Path]


ShaderNames = dict[tuple[bytes, str], Shader | None]


def nvn2_keys(control: bytes, code: bytes) -> tuple[bytes, bytes]:
    # shader_split.key_ctl clears the section length. MacNativeGames also
    # clears the words that Pokopia rewrites before binding a shader.
    header = bytearray(control[:NVN2_KEY_CTL])
    header[0x30:0x34] = bytes(4)
    native = hashlib.sha256(header)
    native.update(code)
    header[0x08:0x0c] = bytes(4)
    header[0x20:0x28] = bytes(8)
    source = hashlib.sha256(header)
    source.update(code)
    return source.hexdigest().encode(), native.hexdigest()[:16].encode()


def nvn2_names(title: str, profile: seeds.Game | None, folders: list[Path]) -> ShaderNames:
    names: ShaderNames = {}
    registered = profile.builds() if profile else {}
    for folder in folders:
        packages = folder.parent.parent / 'shader' / 'pkg'
        if folder.parent.name != 'profile' or not packages.is_dir():
            continue
        local = seeds.Game(folder)
        if local.get('title_id', '').upper() != title or not seeds.covered_versions(local, registered):
            continue
        stages = seeds.read_shader_map(local)
        if not stages:
            continue
        for prefix, stage in (('vs', 'vertex'), ('ps', 'pixel')):
            for path in sorted(packages.glob(prefix + '_*.bin')):
                for index, key, code, ctl in records(path):
                    if stages.get(key + '_b') != stage or not nvn2_ctl(ctl):
                        continue
                    source, native = nvn2_keys(ctl, code)
                    if native != key.encode():
                        raise ValueError(f'{path.name}:{index}: shader does not match its split key')
                    # Several native shaders can share one name under the broader rule.
                    shader = names.setdefault((source, stage), Shader(native, set()))
                    if shader is None:
                        continue
                    if shader.key == native:
                        shader.builds.add(folder)
                    else:
                        names[source, stage] = None
    return names


def read_list(game: str, source: Path | None, revision: str) -> bytes:
    relative = f'games/{game}/assets/shader_list.tsv'
    with ((source / relative).open('rb') if source else
          urlopen(f'{REPOSITORY}/{revision}/{relative}', timeout=60)) as stream:
        data = stream.read(MAX_LIST + 1)
    if len(data) > MAX_LIST:
        raise ValueError(f'{game}: shader list exceeds {MAX_LIST} bytes')
    return data


def unpack_state(packed: bytes) -> bytes:
    # A z<hex>. token counts zero bytes. Bound the expansion before allocating.
    state = bytearray()
    for i, chunk in enumerate(packed.split(b'z')):
        if i:
            run, dot, chunk = chunk.partition(b'.')
            if not dot or not 1 <= len(run) <= 3 or not HEX.fullmatch(run):
                raise ValueError('invalid zero run')
            count = int(run, 16)
            if not count or len(state) + count > STATE_SIZE:
                raise ValueError('invalid zero run')
            state.extend(bytes(count))
        if len(chunk) % 2 or not HEX.fullmatch(chunk):
            raise ValueError('invalid packed state')
        state.extend(bytes.fromhex(chunk.decode('ascii')))
    if len(state) != STATE_SIZE:
        raise ValueError('unexpected state size')
    return bytes(state)


def render_row(key: bytes, names: ShaderNames | None, counts: Counter[str]) -> str | None:
    if len(key) == 2 * (160 + STATE_SIZE) and HEX.fullmatch(key):
        raw = bytes.fromhex(key.decode('ascii'))
        vs, fs = raw[:80].rstrip(b'\0'), raw[80:160].rstrip(b'\0')
        state = raw[160:]
    else:
        if len(key) > 2 * (160 + STATE_SIZE) or key.count(b':') != 2:
            raise ValueError('unknown pipeline layout')
        vs, fs, packed = key.split(b':')
        state = unpack_state(packed)
    if not VARIANT.fullmatch(vs) or (fs and not VARIANT.fullmatch(fs)):
        raise ValueError('unknown shader name')
    if state[0] != 0 or state[1] != int(bool(fs)):
        raise ValueError('unexpected shader stages')
    # Only bit zero means alpha-to-coverage. Other bits select MacNativeGames variants.
    if int.from_bytes(state[A2C:A2C + 4], 'little') > 1:
        counts['rows with extra a2c bits'] += 1
        return None
    if names is not None:
        v = names.get((vs[:64], 'vertex'))
        f = names.get((fs[:64], 'pixel')) if fs else None
        if v is None or (fs and (f is None or v.builds.isdisjoint(f.builds))):
            counts['rows without a unique match in one build'] += 1
            return None
        vs, fs = v.key, f.key if f else b''
    vertex = (vs[:16] + b'_b').ljust(24, b'\0')
    fragment = (fs[:16] + b'_b' if fs else b'').ljust(24, b'\0')
    return 'R\t' + (vertex + fragment + state).hex()


def render_rows(data: bytes, counts: Counter[str], names: ShaderNames | None) -> Iterator[str]:
    for line in data.splitlines():
        if not line.startswith(b'R\t'):
            continue
        counts['render'] += 1
        try:
            _, key, flags = line.split(b'\t')
            if flags not in (b't', b'm', b'tm'):
                raise ValueError('unknown warm-up flags')
            row = render_row(key, names, counts)
        except ValueError:
            counts['unsupported rows'] += 1
            continue
        if row is not None:
            yield row


def batches(rows: Iterator[str]) -> Iterator[list[str]]:
    while batch := list(islice(rows, seeds.PARSE_BATCH_SIZE)):
        yield batch


def plan_game(game: str, data: bytes, parser: seeds.PipelineParser,
              local_profiles: dict[str, list[Path]]) -> seeds.Update | None:
    title = TITLES[game]
    directory = seeds.GAMES / title
    label = f'{game} ({title})'
    rule = re.search(rb'^# Shader key rule:[ \t]*(.*)$', data, re.MULTILINE)
    profile = seeds.load_repo_profile(directory)
    names = None
    if rule and rule[1].strip() == NVN2_RULE and title.startswith('04'):
        names = nvn2_names(title, profile, local_profiles.get(title, []))
        if not names:
            print(f'{label}: skipped, need a local Switch 2 build with shader/pkg and profile (--games-dir)')
            return None
    elif rule:
        print(f'{label}: skipped, unsupported shader key rule {rule[1].decode("ascii", "replace").strip()}')
        return None
    shaders, _ = seeds.validation_tables(title, profile, set(), local_profiles)
    path, original, seed, _, remove, remove_original = seeds.load_manifest(directory)

    # Compare normalized keys only over the state present in both formats.
    # A later nxnative field (e.g. border) must not make a covered row look new.
    existing: set[bytes] = set()
    for batch in batches(row for row in seed.splitlines() if row.startswith('R\t') and seeds.ROW.fullmatch(row)):
        for info in parser.parse_many(batch).values():
            if info is not None:
                existing.add(info[4][:KEY_SIZE])

    counts: Counter[str] = Counter()
    unique: set[bytes] = set()
    additions: list[str] = []
    for batch in batches(render_rows(data, counts, names)):
        parsed = parser.parse_many(batch)
        for row in batch:
            info = parsed[row]
            if info is None:
                counts['invalid pipelines'] += 1
                continue
            key = info[4][:KEY_SIZE]
            if key in unique:
                continue
            unique.add(key)
            if key in existing:
                counts['covered'] += 1
            elif shaders and (reason := seeds.check_stages(row, parsed, shaders)):
                counts[reason] += 1
            else:
                additions.append(row + '\n')
    details = ', '.join(f'{n:,} {kind}' for kind, n in sorted(counts.items()) if kind not in ('render', 'covered'))
    print(f'{label}: {counts["render"]:,} render, {len(unique):,} unique, {counts["covered"]:,} covered, '
          f'{len(additions):,} new' + (f', {details}' if details else '') +
          (' (no local shader map)' if not shaders else ''))
    if not additions:
        return None
    tail = f'# MacNativeGames games/{game}/assets/shader_list.tsv\n' + ''.join(additions)
    payload = seeds.append_manifest(original, seed, tail)
    message = f'Import {len(additions):,} MacNativeGames render pipelines.'
    return seeds.Update(path, original, payload, game, message, remove, remove_original)


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('games', nargs='+', choices=sorted(TITLES), help='MacNativeGames folders')
    where = cli.add_mutually_exclusive_group()
    where.add_argument('--source', type=Path, help='local MacNativeGames checkout instead of GitHub')
    where.add_argument('--revision', help='fetch a specific MacNativeGames commit (default: main)')
    cli.add_argument('--games-dir', action='append', type=Path, default=[], help='build or profile root to check shader maps')
    cli.add_argument('--apply', action='store_true', help='write the proposed changes locally')
    args = cli.parse_args()
    if args.revision is not None and not re.fullmatch(r'[0-9a-f]{40}', args.revision):
        cli.error('--revision needs a full commit ID')
    try:
        profiles = seeds.discover_local_profiles(args.games_dir)
        updates = []
        with TemporaryDirectory() as work:
            parser = seeds.compile_parser(Path(work))
            for game in dict.fromkeys(args.games):
                data = read_list(game, args.source, args.revision or 'main')
                update = plan_game(game, data, parser, profiles)
                if update:
                    updates.append(update)
        if not updates:
            print('No manifest updates.')
        elif args.apply:
            seeds.apply(updates)
            print(f'Updated {len(updates)} manifest(s).')
        else:
            print(f'Preview only. Use --apply to update {len(updates)} manifest(s).')
    except (OSError, ValueError, RuntimeError, EOFError, HTTPException, subprocess.CalledProcessError) as exc:
        print(f'[RED] {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
