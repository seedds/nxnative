#!/usr/bin/env python3
"""The DM_* environment switches the code reads, as one table: docs/env_switches.tsv (name, class, meaning; class and meaning kept by hand, docs/development.md says what
the classes are), and the opt-in player-build filter header dm/ios/Sources/player_env.h generated from it.
  env_switches.py               write docs/env_switches.tsv and dm/ios/Sources/player_env.h
  env_switches.py --player-env  write dm/ios/Sources/player_env.h from docs/env_switches.tsv
  env_switches.py --check       exit 1 when the table or player_env.h is stale, or a row has no meaning or an unknown class
Any mode prints the names the docs quote that nothing reads (a removed switch a doc may still describe as working)."""
from pathlib import Path
import re
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
TABLE = REPO / 'docs/env_switches.tsv'
PLAYER_ENV_H = REPO / 'dm/ios/Sources/player_env.h'
HEAD = 'name\tclass\tmeaning\n'
CLASSES = ('player', 'path', 'switch', 'diagnostic', 'test')
CODE = ('.c', '.m', '.h', '.inc', '.swift', '.py', '.sh', '.S')
NAME = r'DM_[A-Z0-9_]*[A-Z0-9]'
READ = r'(?:getenv\(|environ(?:\.get\(|\[))\s*["\'](' + NAME + r')["\']'   # a literal name in getenv(…), os.environ.get(…) or os.environ[…]

# Path/switch keys that player builds must still block in Documents/env.txt and dm/env.txt:
# bundle-internal paths, launcher/execve IPC, and offline build/packer/capture/tool keys.
# All diagnostic/test rows, all non-player DM_NVN_* rows, and any unknown DM_* key are blocked automatically.
PLAYER_ENV_BLOCK = frozenset({
    # Bundle-internal & launcher/execve IPC
    'DM_APP_DM',
    'DM_CONTROL_NACP',
    'DM_EMBED_TAG',
    'DM_ENV_FILE_KEYS',
    'DM_ENV_LAUNCH_KEYS',
    'DM_EXEC_OUT',
    'DM_LAUNCH_PARAM',
    'DM_MSL_DIR',
    'DM_OBSOLETE',
    'DM_OPEN_USERS',
    'DM_PREV_PROGRAM',
    'DM_PROGRAM',
    'DM_PROGRAMS',
    'DM_PROGRAM_ID',
    'DM_PSO_BUNDLE',
    'DM_RELAUNCH',
    'DM_RESTART_OUT',
    'DM_ROMFS_PROGRAMS',
    'DM_SAVE_SYNC_CHOICE',
    # Offline build, packer, Xcode, capture, and tool-only keys
    'DM_ALLOW_OTHER_METAL',
    'DM_APP_VERSION',
    'DM_BUNDLE_ID',
    'DM_COPY_GAME_RESOURCES',
    'DM_COPY_ROMFS',
    'DM_DISPLAY_NAME',
    'DM_ENTITLEMENTS',
    'DM_ENV_FILE',
    'DM_GAME',
    'DM_GAMES_DIR',
    'DM_GAMES_FIRST',
    'DM_GLSLC_CAPTURE',
    'DM_GL_CAPTURE',
    'DM_GL_CAPTURE_COMPILER',
    'DM_GL_CAPTURE_PYTHON',
    'DM_GL_RENDERPROGS',
    'DM_ICON',
    'DM_IOS_ROMFS_OVERLAY',
    'DM_IOS_VARIANT',
    'DM_JIT_CAPTURE',
    'DM_JIT_SERVE',
    'DM_MEASURE_LOCK',
    'DM_NRO_DIR',
    'DM_OODLE_HOST',
    'DM_OODLE_JOB',
    'DM_OODLE_MODULES',
    'DM_OODLE_SERVE',
    'DM_PATCH_FRONT',
    'DM_PREWARM_UPLOAD_URL',
    'DM_PSO_DEFAULT_GPU',
    'DM_PSO_GPUS',
    'DM_PSO_HOST',
    'DM_PSO_IOS_MIN',
    'DM_PSO_PREBUILD_DEPTH',
    'DM_PSO_PREBUILD_OUT',
    'DM_PSO_PREBUILD_THREADS',
    'DM_PYTHON',
    'DM_REWRITE_J',
    'DM_SCHEME_NAME',
    'DM_SHADER_FILES',
    'DM_SPLIT_REGISTERED_MAP',
    'DM_TEAM_ID',
    'DM_UE_SHADERS',
    'DM_VK_CAPTURE',
    'DM_XCODE_DERIVED_DATA',
    'DM_XCODE_PROJECT_DIR',
    'DM_YAZ0_NATIVE',
})


def tracked():
    out = subprocess.run(['git', 'ls-files', 'dm', 'gui', 'scripts', 'docs', 'README.md'], cwd=REPO, capture_output=True, text=True, check=True).stdout.split('\n')
    return [p for p in out if p and 'third_party' not in p.split('/')]


def scan():
    """({switch: files that read it}, {name quoted in the docs: docs})"""
    reads, docs, macros, direct = {}, {}, set(), set()
    for p in tracked():
        if p == 'dm/ios/Sources/player_env.h': continue   # generated from docs/env_switches.tsv; never feeds back into the catalog
        path = REPO / p
        if not path.is_file(): continue
        text = path.read_text(errors='replace')
        if p.endswith('.md'):
            for n in set(re.findall(r'`(' + NAME + r')', text)): docs.setdefault(n, set()).add(p)
            continue
        if not p.endswith(CODE) and not p.startswith('scripts/'): continue
        # names the code defines as preprocessor macros (the generated profile header's DM_GAME_*, host constants) are not switches, unless something also reads
        # them from the environment (DM_GAME_ENV, which overrides the profile's macro of that name)
        macros |= set(re.findall(r'#\s*define\s+(' + NAME + r')', text))
        for body in re.findall(r'\benum\s*\w*\s*\{([^}]*)\}', text): macros |= set(re.findall(r'\b(' + NAME + r')\s*=', body))   # enum constants too (dm.h DM_QUIT_ARCH_MS)
        is_test = '/tests/' in p.lower()
        if is_test:   # a test's own switches only; the names in its fixtures are data
            found = re.findall(READ, text)
        elif p.endswith('.sh'): found = re.findall(r'\$\{?(' + NAME + r')\b', text) + re.findall(r'["\'](' + NAME + r')["\']', text)
        else: found = re.findall(r'["\'](' + NAME + r')=?["\']', text)   # any quoted name: helpers such as envdir("DM_TEMP", …) read it for their caller
        direct |= set(re.findall(READ, text))
        if not is_test:
            for fam in set(re.findall(r'["\'](' + NAME + r'_)%[duix]', text)): reads.setdefault(fam + '<n>', set()).add(p)
        for n in set(found): reads.setdefault(n, set()).add(p)
    for n in macros - direct: reads.pop(n, None); docs.pop(n, None)
    return reads, docs


def guess(name, files, player):   # a new row's class, for whoever writes its meaning to correct
    if name in player: return 'player'
    if all('/tests/' in f.lower() for f in files): return 'test'
    if re.search(r'_(DIR|PATH|FILE|ROOT)$', name): return 'path'
    return 'diagnostic'


def rows():
    """(table text, rows without a meaning or with an unknown class, names the docs quote that nothing reads)"""
    reads, docs = scan()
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
    unread = sorted(n for n in docs if n not in reads and not n.endswith('_') and n + '_<n>' not in reads)
    return HEAD + ''.join(out), bad, unread


def player_env_allowed(table_text):
    """Return (sorted exact DM_* names, sorted DM_* prefixes) allowed in opt-in player builds."""
    exact, prefixes = [], []
    for line in table_text.split('\n')[1:]:
        f = line.split('\t')
        if len(f) != 3 or not f[0].startswith('DM_'): continue
        name, cls = f[0], f[1]
        # These Mac-only switches select a bundled display overlay and a larger
        # guest heap. Neither path exists in the iOS player.
        if name in ('DM_CANVAS_4K', 'DM_HEAP_EXTRA'): continue
        if cls == 'player':
            pass
        elif cls in ('path', 'switch'):
            if name in PLAYER_ENV_BLOCK or name.startswith(('DM_RESOURCE_', 'DM_NVN_')): continue
        else:
            continue
        if name.endswith('_<n>'):
            prefixes.append(name[:-3])
        else:
            exact.append(name)
    return sorted(exact), sorted(prefixes)


def render_player_env(table_text):
    exact, prefixes = player_env_allowed(table_text)
    lines = [
        '// Generated by dm/tools/env_switches.py from docs/env_switches.tsv; do not edit by hand.',
        '// Opt-in player builds (DM_PLAYER_BUILD=1) default-block DM_* keys in saved/bundled env.txt',
        '// except player settings and supported runtime path/switch keys. Launcher-owned UI keys are',
        '// additionally protected by launcher_keys in dm/ios/Sources/main.m.',
        '#pragma once',
        '#include <string.h>',
        'static inline int dm_player_diagnostic_key(const char *key) {',
        '    if (strncmp(key, "DM_", 3) != 0) {',
        '        return !strncmp(key, "MTL_DEBUG_", 10) || !strcmp(key, "MTL_SHADER_VALIDATION");',
        '    }',
        '    static const char *const allowed[] = {',
    ]
    for i in range(0, len(exact), 4):
        chunk = ', '.join(f'"{n}"' for n in exact[i:i + 4])
        lines.append(f'        {chunk},')
    lines.extend([
        '    };',
        '    size_t lo = 0, hi = sizeof allowed / sizeof *allowed;',
        '    while (lo < hi) {',
        '        size_t mid = lo + (hi - lo) / 2;',
        '        int cmp = strcmp(key, allowed[mid]);',
        '        if (!cmp) return 0;',
        '        if (cmp < 0) hi = mid; else lo = mid + 1;',
        '    }',
    ])
    if prefixes:
        lines.append('    static const char *const allowed_prefixes[] = {')
        for p in prefixes:
            lines.append(f'        "{p}",')
        lines.extend([
            '    };',
            '    for (size_t i = 0; i < sizeof allowed_prefixes / sizeof *allowed_prefixes; i++) {',
            '        if (!strncmp(key, allowed_prefixes[i], strlen(allowed_prefixes[i]))) return 0;',
            '    }',
        ])
    lines.extend([
        '    return 1;',
        '}',
        '',
    ])
    return '\n'.join(lines)


if __name__ == '__main__':
    if sys.argv[1:] == ['--player-env']:
        hdr = render_player_env(TABLE.read_text())
        PLAYER_ENV_H.write_text(hdr)
        exact, prefixes = player_env_allowed(TABLE.read_text())
        print(f'{PLAYER_ENV_H.relative_to(REPO)}: {len(exact)} exact keys, {len(prefixes)} prefixes')
        sys.exit(0)
    text, bad, unread = rows()
    hdr = render_player_env(text)
    if unread: print('quoted in the docs but read nowhere (check that each mention says it was removed): ' + ' '.join(unread))
    if sys.argv[1:] == ['--check']:
        problems = []
        if not TABLE.exists() or TABLE.read_text() != text: problems.append('docs/env_switches.tsv does not list the switches the code reads: run dm/tools/env_switches.py, then write the new rows\' meanings')
        if bad: problems.append('switches without a meaning or a class (one of ' + ', '.join(CLASSES) + '): ' + ' '.join(bad))
        if not PLAYER_ENV_H.exists() or PLAYER_ENV_H.read_text() != hdr: problems.append('dm/ios/Sources/player_env.h is out of date with docs/env_switches.tsv: run dm/tools/env_switches.py --player-env')
        print('\n'.join(problems))
        sys.exit(1 if problems else 0)
    TABLE.write_text(text)
    PLAYER_ENV_H.write_text(hdr)
    exact, prefixes = player_env_allowed(text)
    print(f'{TABLE.relative_to(REPO)}: {text.count(chr(10)) - 1} switches, {len(bad)} without a meaning; {PLAYER_ENV_H.relative_to(REPO)}: {len(exact)} exact, {len(prefixes)} prefixes')
