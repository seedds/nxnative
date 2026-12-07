#!/usr/bin/env python3
"""Refresh the Frame rate patch column in dm/games/README.md from the profiles."""
import re
import sys

import docs_patches
from docs_symptoms import slug

OUT = docs_patches.REPO / 'dm/games/README.md'
NOTE = '<!-- frame-rate-note -->'
COLUMN = 'Frame rate patch'
ROW = re.compile(r'^\| \[[^\]]+\]\(([0-9A-F]{16})/README\.md\) \| `\1` \| ')
FRAME_RATE_HEADING = re.compile(r'^#{2,6} (Frame rate\b.*?)\s*#*$', re.M | re.I)
ROMFS_DEFAULTS = ('basil_defaults.tsv', 'feral_defaults.tsv', 'gro_defaults.tsv', 'ini_defaults.tsv', 'kt_defaults.tsv', 'ue3_defaults.tsv', 'romfs_defaults')


def has_frame_rate_patch(game):
    if game.get('fps_target', '0') != '0' or game.get('present_interval', 'game') == 'display':
        return True
    args = game.get('game_args', '')
    if args:
        entry = docs_patches.classify(docs_patches.SWITCH_BINDING, 'game_args', args)
        if entry and entry['purpose'] == 'frame rate':
            return True
    if any((game.dir / name).exists() for name in ROMFS_DEFAULTS):
        return True
    patches = game.dir / 'patches.py'
    return patches.is_file() and any(
        entry['purpose'] == 'frame rate' for entry in docs_patches.load(patches, game.id).BINDING
    )


def profile_labels(game, target):
    if target == '0':
        return []
    labels = [f'{target} fps target']
    if game.get('fps_max', '60') == '120' or game.get('fps_present', '0') == '120':
        labels.append('120 fps option')
    heading = FRAME_RATE_HEADING.search((game.dir / 'README.md').read_text())
    if heading:
        labels[-1] = f'[{labels[-1]}]({game.id}/README.md#{slug(heading[1])})'
    return labels


def refresh(text):
    intro, heading, tail = text.partition('\n## Games\n')
    table, next_heading, rest = tail.partition('\n## ')
    if not heading or not next_heading:
        raise SystemExit(f'{docs_patches.rel(OUT)}: cannot find the Games section')

    header = next((line for line in table.split('\n') if line.startswith('| Game |')), '')
    header_cells = re.split(r'(?<!\\) \| ', header.removesuffix(' |')) if header else []
    if len(header_cells) != 7 or header_cells[-1] != COLUMN:
        raise SystemExit(f'{docs_patches.rel(OUT)}: expected last games-table column to be {COLUMN!r}')

    games = {game.id: game for game in docs_patches.games()}
    # A secondary program has no row of its own. Its patch needs a label on the parent row.
    needs_note = {
        owner for game in games.values()
        if (owner := game.get('program_of', game.id)) != game.id and has_frame_rate_patch(game)
    }
    lines = []
    for line in table.split('\n'):
        match = ROW.match(line)
        if match:
            game = games[match[1]]
            cells = re.split(r'(?<!\\) \| ', line.removesuffix(' |'))
            if len(cells) != 7:
                raise SystemExit(f'{game.id}: expected seven cells in the games table')
            _, marker, note = cells[-1].partition(NOTE)
            note = note.strip()
            target = game.get('fps_target', '0')
            has_patch = has_frame_rate_patch(game)
            if (marker or note) and not (has_patch or game.id in needs_note):
                raise SystemExit(
                    f'{game.id}: remove {NOTE}; this profile has no frame-rate patch (put measured rates in the game note)'
                )
            if not note and (marker or game.id in needs_note or (target == '0' and has_patch)):
                raise SystemExit(f'{game.id}: add {NOTE} followed by a patch label in the {COLUMN} column')

            rates = profile_labels(game, target)
            if note:
                rates.append(f'{NOTE} {note}')
            cells[-1] = ', '.join(rates) or '—'
            line = ' | '.join(cells) + ' |'
        lines.append(line)
    return intro + heading + '\n'.join(lines) + next_heading + rest


if __name__ == '__main__':
    old = OUT.read_text()
    updated = refresh(old)
    if '--check' in sys.argv[1:]:
        if old != updated:
            sys.exit(f'{docs_patches.rel(OUT)} is out of date: run python3 dm/tools/docs_games.py')
        print(f'{docs_patches.rel(OUT)} is current')
    elif old != updated:
        OUT.write_text(updated)
        print(f'Updated the {COLUMN} column in {docs_patches.rel(OUT)}')
