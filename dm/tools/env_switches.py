#!/usr/bin/env python3
"""The DM_* environment switches the code reads, as one table: docs/env_switches.tsv (name, class, meaning; class and meaning kept by hand, docs/development.md says what
the classes are).
  env_switches.py           write the table: a new switch gets a row with a guessed class and no meaning, a switch nothing reads any more loses its row
  env_switches.py --check   exit 1 when the table does not list exactly the switches the sources read, a row has no meaning or an unknown class,
                            or a manual page quotes a switch nothing reads without saying it was removed
Either prints the doc mentions of a switch nothing reads that still read as a knob: the manual pages (docs/**, README.md) are present tense, so
a removed switch has to say so there. A game note is a record of what was run with what, so its mentions are only counted."""
from pathlib import Path
import re
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
TABLE = REPO / 'docs/env_switches.tsv'
HEAD = 'name\tclass\tmeaning\n'
CLASSES = ('player', 'path', 'switch', 'diagnostic', 'test')
CODE = ('.c', '.m', '.h', '.inc', '.swift', '.py', '.sh', '.S')
NAME = r'DM_[A-Z0-9_]*[A-Z0-9]'
READ = r'(?:getenv\(|environ(?:\.get\(|\[))\s*["\'](' + NAME + r')["\']'   # a literal name in getenv(…), os.environ.get(…) or os.environ[…]
# what a manual page has to say next to a switch nothing reads for the mention to be history and not a knob
GONE = re.compile(r'\bremov\w+|\bno longer|\bnever on main|\bnot on main|\breplac\w+|\bsupersed\w+|\bdropped|\bretired|\bgone\b|\babsent from|\bwas tried|\bprobe of|\ba fork\b|\bnever in|\bnot an environment switch\b', re.I)


def manual(p):    # the pages that describe how things work now; a game note records what a run did
    return p == 'README.md' or (p.startswith('docs/') and '/games/' not in p)


def tracked():
    out = subprocess.run(['git', 'ls-files', 'dm', 'scripts', 'docs', 'README.md'], cwd=REPO, capture_output=True, text=True, check=True).stdout.split('\n')
    return [p for p in out if p and 'third_party' not in p.split('/')]


def scan():
    """({switch: files that read it}, {name quoted in the docs: docs}, {name: [(file, line, text)]})"""
    reads, docs, mentions, macros, direct = {}, {}, {}, set(), set()
    for p in tracked():
        path = REPO / p
        if not path.is_file(): continue
        text = path.read_text(errors='replace')
        if p.endswith('.md'):
            for i, line in enumerate(text.split('\n'), 1):
                for n in set(re.findall(r'`(' + NAME + r')(?:_[*\d]|\b)', line)):
                    docs.setdefault(n, set()).add(p)
                    mentions.setdefault(n, []).append((p, i, line))
            continue
        if not p.endswith(CODE) and not p.startswith('scripts/'): continue
        # names the code defines as preprocessor macros (the generated profile header's DM_GAME_*, host constants) are not switches, unless something also reads
        # them from the environment (DM_GAME_ENV, which overrides the profile's macro of that name)
        macros |= set(re.findall(r'#\s*define\s+(' + NAME + r')', text))
        for body in re.findall(r'\benum\s*\w*\s*\{([^}]*)\}', text): macros |= set(re.findall(r'\b(' + NAME + r')\s*=', body))   # enum constants too (dm.h DM_QUIT_ARCH_MS)
        if '/tests/' in p:   # a test's own switches only; the names in its fixtures are data
            found = re.findall(READ, text)
        elif p.endswith('.sh'): found = re.findall(r'\$\{?(' + NAME + r')\b', text) + re.findall(r'["\'](' + NAME + r')["\']', text)
        else: found = re.findall(r'["\'](' + NAME + r')=?["\']', text)   # any quoted name: helpers such as envdir("DM_TEMP", …) read it for their caller
        direct |= set(re.findall(READ, text))
        if '/tests/' not in p:
            for fam in set(re.findall(r'["\'](' + NAME + r'_)%[duix]', text)): reads.setdefault(fam + '<n>', set()).add(p)
        for n in set(found): reads.setdefault(n, set()).add(p)
    gone = macros - direct
    for n in gone: reads.pop(n, None); docs.pop(n, None); mentions.pop(n, None)
    for n in [n for n in docs if any(m.startswith(n + '_') for m in gone)]:   # `DM_X_*` quoted in the docs is a family of generated macros (DM_GAME_SNOWDROP_*), not a switch
        docs.pop(n, None); mentions.pop(n, None)
    return reads, docs, mentions


def guess(name, files, player):   # a new row's class, for whoever writes its meaning to correct
    if name in player: return 'player'
    if all('/tests/' in f for f in files): return 'test'
    if re.search(r'_(DIR|PATH|FILE|ROOT)$', name): return 'path'
    return 'diagnostic'


def rows():
    """(table text, rows without a meaning or with an unknown class, manual mentions of a removed switch that do not say so, game-note mentions)"""
    reads, docs, mentions = scan()
    player = {l.split('\t')[0] for l in (REPO / 'dm/games/settings.tsv').read_text().split('\n') if l.startswith('DM_')}
    kept = {}
    if TABLE.exists():
        for l in TABLE.read_text().split('\n'):
            f = l.split('\t')
            if len(f) == 3 and f[0].startswith('DM_'): kept[f[0]] = f[1:]
    out, bad = [], []
    for n in sorted(reads):
        cls, meaning = kept.get(n, [guess(n, reads[n], player), ''])
        if cls not in CLASSES or not meaning.strip(): bad.append(n)
        out.append(f'{n}\t{cls}\t{meaning}\n')
    stale = [(n, p, i) for n in docs if n not in reads and not n.endswith('_') and n + '_<n>' not in reads
             and not any(r.startswith(n + '_') for r in reads)   # `DM_X_*` in the docs is the family the table lists as DM_X_<n> or DM_GAME_X_*
             for p, i, line in mentions.get(n, []) if manual(p) and not GONE.search(line)]
    noted = sum(1 for n in docs if n not in reads and not n.endswith('_') and n + '_<n>' not in reads
                and not any(r.startswith(n + '_') for r in reads)
                for p, i, line in mentions.get(n, []) if not manual(p) and not GONE.search(line))
    return HEAD + ''.join(out), bad, sorted(stale), noted


if __name__ == '__main__':
    text, bad, stale, noted = rows()
    if stale:
        print('the manual quotes a switch nothing reads, without saying it was removed:')
        for n, p, i in stale: print(f'  {p}:{i}: {n}')
    if noted: print(f'{noted} mention(s) of a switch nothing reads in the game notes, which record what a run used (not checked)')
    if sys.argv[1:] == ['--check']:
        problems = []
        if not TABLE.exists() or TABLE.read_text() != text: problems.append('docs/env_switches.tsv does not list the switches the code reads: run dm/tools/env_switches.py, then write the new rows\' meanings')
        if bad: problems.append('switches without a meaning or a class (one of ' + ', '.join(CLASSES) + '): ' + ' '.join(bad))
        if stale: problems.append(f'{len(stale)} manual mention(s) of a removed switch that read as a knob: say it was removed, or drop the mention')
        print('\n'.join(problems))
        sys.exit(1 if problems else 0)
    TABLE.write_text(text)
    print(f'{TABLE.relative_to(REPO)}: {text.count(chr(10)) - 1} switches, {len(bad)} without a meaning')
