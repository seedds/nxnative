"""The repository's own Markdown stays navigable: every relative link and #anchor resolves (GitHub's heading anchors), every game profile has its note
(dm/games/<id>/README.md) and a row with current frame-rate patch labels in dm/games/README.md, the symptom index (docs/agents/symptoms.md) is the one dm/tools/docs_symptoms.py writes from
docs/reference, the patch index (docs/agents/game-patches.md) is the one dm/tools/docs_patches.py writes from the patch files, host tables and profiles, and the entry points stay short: AGENTS.md at most 2,500 words, each numbered guide in docs/agents at most 6,000 (a new finding goes into a game note or a
reference, not into these). Third-party trees are left out. No game files needed."""
from pathlib import Path
import re
import subprocess
import sys
import unittest
from urllib.parse import unquote

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/tools'))
import docs_games   # noqa: E402
import docs_symptoms   # noqa: E402
import docs_patches   # noqa: E402
sys.path.insert(0, str(REPO / 'dm/games'))
import profile_guess   # noqa: E402

SKIP = ('third_party', 'node_modules')
AGENTS_WORDS, GUIDE_WORDS = 2500, 6000


def md_files():
    # tracked and new (not ignored) Markdown files; without git, a walk of the tree
    try:
        out = subprocess.run(['git', 'ls-files', '-co', '--exclude-standard', '*.md'], cwd=REPO, capture_output=True, text=True, check=True).stdout.split('\n')
        files = [REPO / p for p in out if p]
    except (OSError, subprocess.CalledProcessError):
        files = [p for p in REPO.rglob('*.md') if '.git' not in p.relative_to(REPO).parts]
    return sorted(p for p in files if p.is_file() and not any(s in p.relative_to(REPO).parts for s in SKIP))


ANCHORS = {}


def anchors(path):   # the anchors GitHub gives the headings of a Markdown file (repeated headings get -1, -2, …)
    if path not in ANCHORS:
        seen, out, fence = {}, set(), False
        for line in path.read_text(errors='replace').split('\n'):
            if line.startswith('```'): fence = not fence
            if fence: continue
            m = re.match(r'#{1,6}\s+(.*?)\s*#*$', line)
            if not m: continue
            s = docs_symptoms.slug(m.group(1)); n = seen.get(s, 0); seen[s] = n + 1
            out.add(s if n == 0 else f'{s}-{n}')
        ANCHORS[path] = out
    return ANCHORS[path]


def links(path):   # (line number, target) of every inline link outside code
    text = re.sub(r'```.*?```', lambda m: '\n' * m.group(0).count('\n'), path.read_text(errors='replace'), flags=re.S)
    for n, line in enumerate(text.split('\n'), 1):
        line = re.sub(r'`[^`]*`', '', line)
        for m in re.finditer(r'\]\(([^)\s]+)(?:\s+"[^"]*")?\)', line):
            yield n, m.group(1).strip('<>')


class Links(unittest.TestCase):
    def test_relative_links_and_anchors_resolve(self):
        bad = []
        for p in md_files():
            for n, t in links(p):
                if re.match(r'[a-z][a-z0-9+.-]*:', t, re.I): continue   # http:, https:, mailto:
                file, _, anchor = t.partition('#')
                dest = (p.parent / unquote(file)).resolve() if file else p
                where = f'{p.relative_to(REPO)}:{n}: {t}'
                if not dest.exists(): bad.append(f'{where} (no such file)'); continue
                if anchor and dest.suffix == '.md' and unquote(anchor).lower() not in anchors(dest): bad.append(f'{where} (no such heading)')
        self.assertEqual(bad, [], '\n'.join(bad))


class GameNotes(unittest.TestCase):
    def test_every_profile_has_a_note_and_a_row(self):
        games = REPO / 'dm/games'
        profiles = sorted(d.name for d in games.iterdir() if (d / 'game.tsv').is_file())
        rows = set(re.findall(r'^\| \[[^\]]+\]\(([0-9A-F]{16})/README\.md\) \| `([0-9A-F]{16})`', (games / 'README.md').read_text(), re.M))
        self.assertTrue(profiles)
        for g in profiles:
            self.assertTrue((games / g / 'README.md').is_file(), f'dm/games/{g} has no README.md (its game note)')
            if re.search(r'^program_of\t', (games / g / 'game.tsv').read_text(), re.M): continue   # a program of a game of several programs: packed with its first program, whose row it is
            self.assertIn((g, g), rows, f'dm/games/{g} has no row in the games table of dm/games/README.md')
        for g, _ in rows:
            self.assertIn(g, profiles, f'the games table lists {g}, which has no profile')

    def test_survey_knows_the_unity_versions_read(self):   # the survey tells a Unity game's reader whether its version was read before (profile_guess.py UNITY_READ)
        def versions(text): return {('6000' if a == '6' else a) + '.' + b for a, b in re.findall(r'\bUnity (\d+)\.(\d+)', text)}   # Unity 6.3 is 6000.3
        table = versions('\n'.join(re.findall(r'^\| \[.*', (REPO / 'dm/games/README.md').read_text(), re.M)))
        read = profile_guess.UNITY_READ
        self.assertLessEqual({'2018.4', '2022.3', '6000.3'}, table)   # the table still names versions this way
        self.assertEqual(sorted(table - set(read)), [], 'the games table has games on Unity versions that UNITY_READ (dm/games/profile_guess.py) lacks: add them')
        others = set(read) - table
        self.assertEqual(sorted(others - versions((REPO / 'docs/reference/shaders.md').read_text())), [], 'UNITY_READ (dm/games/profile_guess.py) lists Unity versions no registered game has and docs/reference/shaders.md does not record')
        self.assertEqual(list(read), sorted(set(read), key=lambda v: tuple(map(int, v.split('.')))))

    def test_frame_rate_column_is_current(self):
        text = docs_games.OUT.read_text()
        self.assertTrue(text == docs_games.refresh(text), 'Frame rate patch column is out of date: run python3 dm/tools/docs_games.py')

    def test_frame_rate_patch_column_guards(self):
        text = docs_games.OUT.read_text()
        with self.assertRaises(SystemExit) as cm:
            docs_games.refresh(text.replace('| Frame rate patch |', '| Frame rate |', 1))
        self.assertIn('Frame rate patch', str(cm.exception))

        # A native game with no frame-rate patch may not carry a frame-rate-note measurement.
        bad_note = text.replace(
            '| [Borderlands 3](01009970122E4000/README.md) | `01009970122E4000` | 1.0.3 (Mac opening verified) | 16.2.3 | Unreal Engine 4.24, Wwise, Havok | NVN | — |',
            '| [Borderlands 3](01009970122E4000/README.md) | `01009970122E4000` | 1.0.3 (Mac opening verified) | 16.2.3 | Unreal Engine 4.24, Wwise, Havok | NVN | <!-- frame-rate-note --> [59.7 fps in Chapter 1 on Mac](01009970122E4000/README.md#frame-rate) |',
            1,
        )
        self.assertNotEqual(bad_note, text)
        with self.assertRaises(SystemExit) as cm:
            docs_games.refresh(bad_note)
        self.assertIn('01009970122E4000', str(cm.exception))

        # Staged RomFS defaults and game_args frame-rate patches still require a patch label.
        for gid in ('0100041018810000', '01009040091E0000'):
            missing = re.sub(
                rf'^(\| \[[^\]]+\]\({gid}/README\.md\) \| `{gid}` \| .* \| )<!-- frame-rate-note --> .* \|$',
                r'\1— |',
                text,
                count=1,
                flags=re.M,
            )
            self.assertNotEqual(missing, text)
            with self.assertRaises(SystemExit) as cm:
                docs_games.refresh(missing)
            self.assertIn(gid, str(cm.exception))


class SymptomIndex(unittest.TestCase):
    def test_index_is_current(self):
        self.assertEqual(docs_symptoms.OUT.read_text(), docs_symptoms.index(), 'docs/agents/symptoms.md is out of date: run dm/tools/docs_symptoms.py')


class PatchIndex(unittest.TestCase):
    def test_index_is_current(self):
        self.assertEqual(docs_patches.OUT.read_text(), docs_patches.page(), 'docs/agents/game-patches.md is out of date: run dm/tools/docs_patches.py')

    def test_switches_cover_header_and_header_one(self):
        keys = {k for k, _, _ in docs_patches.switches(docs_patches.games())}
        self.assertLessEqual({'programs', 'op_mode', 'fps_target', 'invalidate_wait'}, keys)

    def test_locator_classification_and_watch_list(self):
        self.assertEqual(docs_patches.rule_locator({'name': 'a', 'size': 4, 'fingerprints': ['0' * 64]}), 'fingerprint')
        self.assertEqual(docs_patches.rule_locator({'name': 'a', 'size': 4, 'fingerprints': ['0' * 64], 'find': lambda fn: None}), 'fingerprint + find')
        self.assertEqual(docs_patches.rule_locator({'name': 'a', 'calls': 'sym', 'find': lambda fn: None}), 'structural')
        self.assertEqual(docs_patches.rule_locator({'name': 'a', 'locate': lambda m: None}), 'structural')
        self.assertEqual(docs_patches.rule_fns({'name': 'a', 'size': 4, 'fingerprints': ['0' * 64], 'called_by': {'size': 8, 'fingerprints': ['1' * 64], 'call': 0}}), 2)
        text = docs_patches.OUT.read_text()
        self.assertIn('### Update resilience (locators)', text)
        self.assertIn('## Fingerprint watch list', text)
        self.assertIn('| Now → goal | Locator | Patch | Purpose | Status | Evidence | Games | Where | Why |', text)
        self.assertIn('| Game | Cuts | Gates | Frame-step and stub sites | Function-matched rules | Host rows | Binding | Locator |', text)
        gaps_sec = text.split('## Gaps', 1)[1].split('## Fingerprint watch list', 1)[0]
        gap_rows = [l for l in gaps_sec.splitlines() if l.startswith('| `')]
        self.assertTrue(gap_rows)
        for row in gap_rows:
            loc_cell = row.split('|')[2].strip()
            self.assertTrue(any(loc_cell.startswith(f'`{k}`') for k in ('runtime', 'structural', 'fingerprint', 'fixed')), row)
        self.assertIn('- **anchored frame step** (`structural`,', text)
        self.assertIn('(`fingerprint + find`,', text)
        self.assertIn('- **function-matched frame step** (`fingerprint`,', text)
        watch = text.split('## Fingerprint watch list', 1)[1].split('## Summary', 1)[0]
        rows = [l for l in watch.splitlines() if l.startswith('| `')]
        for row in rows:
            self.assertTrue(row.startswith('| `fingerprint'), row)


class Length(unittest.TestCase):
    def test_entry_points_stay_short(self):
        words = lambda p: len(p.read_text().split())
        self.assertLessEqual(words(REPO / 'AGENTS.md'), AGENTS_WORDS, 'AGENTS.md: put game facts in the game note, mechanisms in docs/reference')
        for p in sorted((REPO / 'docs/agents').glob('0*.md')):
            self.assertLessEqual(words(p), GUIDE_WORDS, f'{p.relative_to(REPO)}: put findings in docs/reference or the game notes')

    def test_agents_states_no_game_count(self):   # a count there was edited by most commits that touched the file, and conflicted between pull requests; the games table is the count
        count = re.search(r'\b(\d+|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|one hundred)(?:-\w+)?)\s+(?:\w+\s+)?games\b', (REPO / 'AGENTS.md').read_text(), re.I)
        self.assertIsNone(count, f'AGENTS.md: {count and count.group(0)!r}: say "the games in the games table" instead of a number')


if __name__ == '__main__':
    unittest.main()
