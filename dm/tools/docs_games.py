#!/usr/bin/env python3
"""Refresh the Frame rate column in dm/games/README.md from the profiles."""
import re
import sys

import docs_patches
from docs_symptoms import slug

OUT = docs_patches.REPO / 'dm/games/README.md'
NOTE = '<!-- frame-rate-note -->'
ROW = re.compile(r'^\| \[[^\]]+\]\(([0-9A-F]{16})/README\.md\) \| `\1` \| ')
FRAME_RATE_HEADING = re.compile(r'^#{2,6} (Frame rate\b.*?)\s*#*$', re.M | re.I)


def has_frame_rate_mode(game):
    if game.get('fps_target', '0') != '0' or game.get('present_interval', 'game') == 'display':
        return True
    patches = game.dir / 'patches.py'
    return patches.is_file() and any(
        entry['purpose'] == 'frame rate' for entry in docs_patches.load(patches, game.id).BINDING
    )


def profile_labels(game, target):
    if target == '0':
        return []
    labels = [f'{target} fps target']
    if game.get('fps_max', '60') == '120':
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

    games = {game.id: game for game in docs_patches.games()}
    # A secondary program has no row of its own. Its mode needs a label on the parent row.
    needs_note = {
        owner for game in games.values()
        if (owner := game.get('program_of', game.id)) != game.id and has_frame_rate_mode(game)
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
            if not note and (marker or game.id in needs_note or (target == '0' and has_frame_rate_mode(game))):
                raise SystemExit(f'{game.id}: add {NOTE} followed by a label for the documented mode in the Frame rate column')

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
        print(f'Updated the Frame rate column in {docs_patches.rel(OUT)}')
