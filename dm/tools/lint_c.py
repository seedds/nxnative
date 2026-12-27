#!/usr/bin/env python3
# C and Objective-C lint of dm/host and dm/gfx, as CI runs it (.github/workflows/lint-c.yml). Two commands:
#   compdb  writes the compile database dm/host/gen/compile_commands.json from dry runs of the Makefiles (make -n -B): the host (dm/host), the texture tests (dm/gfx/tex/tests),
#           every graphics test (dm/gfx/tests) and the host tests (dm/host/tests), all for one profile (--game, default GAME or Super Mario Bros. Wonder).
#           A source compiled by several of them keeps the first command (the host's). Third-party sources (dm/third_party) are left out.
#   tidy    runs clang-tidy (the checks in .clang-tidy) on every source of the database and counts its findings per file and check, without line numbers, so that moving code does not
#           change them. The counts are a ratchet, as dm/tools/lint_python.py's: more findings than dm/tools/lint_c_baseline.tsv lists for a file and check fail (a new one), and so
#           do fewer (a fixed finding still listed: run --update). So the baseline only shrinks:
#             --update      lowers counts to what the code has now and drops fixed entries; it never adds one (a new finding is fixed, or, when it is a false positive, silenced
#                           on its line with `// NOLINT(<check>)` and a reason)
#             --rebaseline  writes every current finding: only with a raised LLVM_VERSION in .github/workflows/lint-c.yml, whose findings change with it
#             --against REV fails when the baseline has an entry or a count that REV's has not, unless LLVM_VERSION increased since REV (CI uses the pull request's base)
#             --changed-since REV leaves out the test sources that are as at REV and have no current result in the cache. Most GPU tests include the renderer they test,
#                           so one line in nvn_mtl.m re-checked it some 220 times over, a quarter of an hour on GitHub's runner. The renderer itself is always checked, and a
#                           run that left sources out does not report fixed findings. CI uses it on pull requests; a push to main checks every source
#           --report FILE writes every finding with its line. Sources named on the command line are checked alone: quicker while fixing, but such a run does not report fixed
#           findings (a file's findings also come from the sources including it).
# Under GitHub Actions, tidy also writes to the job summary.
# LLVM's clang-tidy is needed (Apple's toolchain has none): LLVM=<folder with bin/> (a release from github.com/llvm/llvm-project), else Homebrew's llvm@23 or llvm, else PATH.
# The baseline names the LLVM it was made with, the release CI downloads (LLVM_VERSION in .github/workflows/lint-c.yml; test_lint_c.py keeps the two in step); another major
# version finds other things, and tidy says so.
# Usage: lint_c.py compdb [--game ID] | tidy [--update | --rebaseline] [--against REV] [--changed-since REV] [--report FILE] [--cache-dir DIR] [-j N] [FILE...]
import argparse, collections, concurrent.futures, hashlib, json, os, pathlib, re, shlex, shutil, subprocess, sys, threading

REPO = pathlib.Path(__file__).resolve().parents[2]
DB_DIR = REPO / 'dm' / 'host' / 'gen'
BASELINE = REPO / 'dm' / 'tools' / 'lint_c_baseline.tsv'
WORKFLOW = '.github/workflows/lint-c.yml'
LINT_DIRS = ('dm/host', 'dm/gfx')
SKIP = ('dm/third_party/', 'dm/host/gen/', 'dm/gfx/nvn/include/')   # third-party code, generated headers, the NVN API header
SOURCES = ('.c', '.m', '.mm', '.cpp')
DEFAULT_GAME = '010015100B514000'

def llvm_tool(name):
    if os.environ.get('LLVM'):
        p = pathlib.Path(os.environ['LLVM']) / 'bin' / name
        if p.exists(): return str(p)
        sys.exit(f'{p} not found (LLVM={os.environ["LLVM"]})')
    for f in ('llvm@23', 'llvm') if shutil.which('brew') else ():
        r = subprocess.run(['brew', '--prefix', f], capture_output=True, text=True)
        p = pathlib.Path(r.stdout.strip()) / 'bin' / name
        if r.returncode == 0 and p.exists(): return str(p)
    if shutil.which(name): return shutil.which(name)
    sys.exit(f'{name} not found: set LLVM=<LLVM folder> or brew install llvm@23')

def rel(p):
    try: return pathlib.Path(p).resolve().relative_to(REPO.resolve()).as_posix()
    except ValueError: return None

def linted(r):
    return r is not None and r.startswith(LINT_DIRS) and not r.startswith(SKIP)

# ---------- compile database ----------
def make_targets(d):
    # every t_* target of a test Makefile (the graphics and host tests), without the sanitizer variants (their sources are the plain tests')
    ts = re.findall(r'^(t_[a-z0-9_]+):', (REPO / d / 'Makefile').read_text(), re.M)
    return sorted({t for t in ts if not re.search(r'tsan|asan|sanitize', t)})

def dry_run(d, targets, game):
    r = subprocess.run(['make', '-n', '-B', '-k', '-w', 'CCACHE=', f'GAME={game}', *targets], cwd=REPO / d, capture_output=True, text=True)
    dirs, out = [REPO / d], []   # make -w names the folder each recursive make enters and leaves
    for line in r.stdout.split('\n'):
        m = re.match(r"make(?:\[\d+\])?: (Entering|Leaving) directory [`']([^']+)'", line)
        if m:
            if m.group(1) == 'Entering': dirs.append(pathlib.Path(m.group(2)))
            elif len(dirs) > 1: dirs.pop()
            continue
        out.append((dirs[-1], line))
    return out

def entries(cwd, line, sysroot):
    try: argv = shlex.split(line)
    except ValueError: return []
    if not argv or os.path.basename(argv[0]) not in ('clang', 'cc', 'clang++', 'gcc'): return []
    flags, srcs, i = [], [], 1
    while i < len(argv):
        a = argv[i]
        if a in ('-o', '-framework', '-MF', '-MT', '-arch'): i += 2; continue
        if a in ('-c', '-Werror', '-MMD', '-MD', '-MP') or a.startswith(('-fsanitize', '-l', '-L', '-Wl,')): i += 1; continue   # -MMD -MP: dm/host's dependency files
        if a.startswith('-'):
            flags.append(a)
            if a in ('-I', '-D', '-include', '-isystem', '-x', '-isysroot', '-iquote'): flags.append(argv[i + 1]); i += 1
        elif a.endswith(SOURCES): srcs.append(a)
        i += 1
    if sysroot and '-isysroot' not in flags: flags = ['-isysroot', sysroot] + flags
    return [{'directory': str(cwd), 'file': str((cwd / s).resolve()), 'arguments': ['clang', *flags, '-c', str((cwd / s).resolve())]} for s in srcs]

def compdb(game):
    # every generated host header (game_profile.h, host_msl_gen.h, arm32_bridges_gen.h, ...) must exist for the sources to parse; dmsh_chain.h is committed
    subprocess.run(['make', '-s', '-C', str(REPO / 'dm/host'), f'GAME={game}', 'host_headers'], check=True)
    sysroot = subprocess.run(['xcrun', '--show-sdk-path'], capture_output=True, text=True).stdout.strip() if sys.platform == 'darwin' else ''
    runs = [('dm/host', ['dmhost']), ('dm/gfx/tex/tests', make_targets('dm/gfx/tex/tests')), ('dm/gfx/tests', make_targets('dm/gfx/tests')),
            ('dm/host/tests', make_targets('dm/host/tests'))]
    db = merge_entries(e for d, targets in runs for cwd, line in dry_run(d, targets, game) for e in entries(cwd, line, sysroot))
    DB_DIR.mkdir(parents=True, exist_ok=True)
    (DB_DIR / 'compile_commands.json').write_text(json.dumps(db, indent=1) + '\n')
    print(f'{DB_DIR.relative_to(REPO)}/compile_commands.json: {len(db)} sources')
    return db

def merge_entries(es):
    # one entry per linted source, the first command that compiles it (the runs go host first), sorted by file
    db, seen = [], set()
    for e in es:
        r = rel(e['file'])
        if linted(r) and r not in seen: seen.add(r); db.append(e)
    return sorted(db, key=lambda e: e['file'])

# ---------- clang-tidy ----------
DIAG = re.compile(r'^(.+?):(\d+):(\d+): (warning|error): (.*?) \[([^\]]+)\]$')

def is_compile_error(diag):
    # parse_diags keeps clang-diagnostic-* only for severity == 'error'
    return diag[3].startswith('clang-diagnostic-')

def tidy_one(tool, f):
    r = subprocess.run([tool, '-p', str(DB_DIR), '--quiet', f], capture_output=True, text=True, cwd=REPO)
    if r.returncode < 0 or 'PLEASE submit a bug report' in r.stderr:   # a crash would otherwise read as a file without findings
        sys.exit(f'[RED] lint_c: clang-tidy crashed on {rel(f)} (exit {r.returncode}):\n{r.stderr[-4000:]}')
    out = parse_diags(r.stdout)
    if r.returncode != 0 and not any(is_compile_error(o) for o in out):
        # e.g. a compile error in an unlinted header (dm/host/gen/, SDK) or a driver error without file:line:col:
        detail = (next((line.strip() for line in r.stdout.splitlines() if ': error:' in line or ': fatal error:' in line or line.startswith(('error:', 'fatal error:'))), '')
                  or next((line.strip() for line in r.stderr.splitlines() if line.strip()), '')
                  or f'clang-tidy exited {r.returncode}')
        out.append((rel(f) or f, 1, 1, 'clang-diagnostic-error', detail))
    return f, out


def parse_depfile(text):
    # GNU Make depfile from `clang -MM -MT dep`: `dep: a.c b.h \\\n  c.h` (handles backslash-escaped spaces).
    joined = text.replace('\\\r\n', ' ').replace('\\\n', ' ')
    _, _, rhs = joined.partition(':')
    deps, cur, i = [], [], 0
    while i < len(rhs):
        ch = rhs[i]
        if ch == '\\' and i + 1 < len(rhs) and rhs[i + 1] in (' ', '#', '$', '\\'):
            cur.append(rhs[i + 1]); i += 2
        elif ch.isspace():
            if cur: deps.append(''.join(cur)); cur = []
            i += 1
        else:
            cur.append(ch); i += 1
    if cur: deps.append(''.join(cur))
    return deps


def tu_deps(entry):
    # Local dependency list of a compile_commands entry via `clang -MM -MT dep`, resolved to absolute paths.
    args = list(entry.get('arguments', []))
    if not args: return None
    cmd = [args[0], '-MM', '-MT', 'dep', '-w', *[a for a in args[1:] if a != '-c']]
    r = subprocess.run(cmd, cwd=entry['directory'], capture_output=True, text=True)
    if r.returncode != 0: return None
    base = pathlib.Path(entry['directory'])
    paths = []
    for p in parse_depfile(r.stdout):
        pp = pathlib.Path(p)
        paths.append(str((pp if pp.is_absolute() else base / pp).resolve()))
    src = str(pathlib.Path(entry['file']).resolve())
    if src not in paths: paths.insert(0, src)
    return sorted(set(paths))


REPO_PREFIX = '<REPO>/'


def _canon_path(p):
    r = rel(p)
    return (REPO_PREFIX + r) if r is not None else str(p)


def _resolve_canon_path(p):
    if p.startswith(REPO_PREFIX):
        return str(REPO.resolve() / p[len(REPO_PREFIX):])
    return p


def _canon_arg(arg, repo_roots):
    for root in repo_roots:
        if arg == root:
            return '<REPO>'
        if arg.startswith(root + os.sep):
            return REPO_PREFIX + arg[len(root) + 1:].replace(os.sep, '/')
        for flag in ('-I', '-isystem', '-iquote', '-include'):
            if arg.startswith(flag + root):
                rest = arg[len(flag) + len(root):]
                if not rest or rest.startswith(os.sep):
                    return flag + '<REPO>' + rest.replace(os.sep, '/')
    return arg


def file_sha256(path, memo, lock=None):
    if lock is not None:
        with lock:
            if path in memo:
                return memo[path]
    elif path in memo:
        return memo[path]
    try:
        h = hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
    except OSError:
        h = None
    if lock is not None:
        with lock:
            memo[path] = h
    else:
        memo[path] = h
    return h


def cache_meta(version, entry, clang_tidy_sha, sdk_id):
    repo_roots = tuple(dict.fromkeys((str(REPO.resolve()), str(REPO))))
    payload = json.dumps({
        'v': 2,
        'version': version,
        'config': clang_tidy_sha,
        'sdk': sdk_id,
        'directory': _canon_path(entry.get('directory', '')),
        'arguments': [_canon_arg(a, repo_roots) for a in entry.get('arguments', [])],
    }, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def cache_path(cache_dir, f):
    key = rel(f) or f
    return pathlib.Path(cache_dir) / f'{hashlib.sha256(key.encode()).hexdigest()}.json'


def cache_load(cache_dir, f, meta, memo):
    p = cache_path(cache_dir, f)
    if not p.is_file(): return None
    try:
        doc = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if doc.get('meta') != meta: return None
    deps = doc.get('deps')
    if not isinstance(deps, dict) or not deps: return None
    for dep_key, saved_sha in deps.items():
        if file_sha256(_resolve_canon_path(dep_key), memo) != saved_sha:
            return None
    return [tuple(d) for d in doc.get('diags', [])]


def cache_save(cache_dir, f, entry, meta, diags, memo, lock=None):
    deps = tu_deps(entry)
    if not deps: return
    dep_hashes = {}
    for dep_path in deps:
        h = file_sha256(dep_path, memo, lock)
        if h is None: return
        dep_hashes[_canon_path(dep_path)] = h
    p = cache_path(cache_dir, f)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f'.{os.getpid()}.{threading.get_ident()}.tmp')
    tmp.write_text(json.dumps({'meta': meta, 'deps': dep_hashes, 'diags': [list(d) for d in diags]}))
    tmp.replace(p)


def sdk_identity():
    if sys.platform != 'darwin' or not shutil.which('xcrun'): return ''
    r = subprocess.run(['xcrun', '--show-sdk-version'], capture_output=True, text=True)
    p = subprocess.run(['xcrun', '--show-sdk-path'], capture_output=True, text=True)
    return f'{r.stdout.strip()}|{p.stdout.strip()}'


def order_files(files):
    # Largest translation units first (e.g. nvn_mtl.m) so heavy files start immediately instead of trailing at the end.
    def size_of(f):
        try: return os.path.getsize(f)
        except OSError: return 0
    return sorted(files, key=lambda f: (-size_of(f), f))

def parse_diags(text):
    # clang-tidy's findings in dm/host and dm/gfx as (file, line, column, check, message); a finding of several checks counts for each
    out = []
    for line in text.split('\n'):
        m = DIAG.match(line)
        if not m: continue
        path, ln, col, severity, msg, checks = m.groups()
        r = rel(path)
        if not linted(r): continue
        for check in checks.split(','):
            # the compiler's own warnings are the build's to report; an error is kept, whatever its name: the static analyzer skips a source that does not compile
            if check.startswith('clang-diagnostic-') and severity != 'error': continue
            out.append((r, int(ln), int(col), check, msg))
    return out

def parse_baseline(text):
    base = collections.Counter()
    for line in text.split('\n'):
        if line and not line.startswith('#'):
            f, check, n = line.split('\t'); base[(f, check)] = int(n)
    return base

def baseline_llvm(text):
    # the LLVM version a baseline was made with (its header), or None
    m = re.search(r'^#.*Made with LLVM (\d+\.\d+\.\d+)', text, re.M)
    return m.group(1) if m else None

def read_baseline():
    return parse_baseline(BASELINE.read_text()) if BASELINE.exists() else collections.Counter()

def compare(counts, base, partial=False):
    # the file/check pairs above the baseline (worse: new findings) and below it (better: fixed findings still listed), each as ((file, check), now, baseline); both fail.
    # A partial run (some sources) finds nothing fixed: a file's findings can come from other sources too (a header, or a test that includes the .c or .m file it tests)
    worse = [(k, n, base.get(k, 0)) for k, n in sorted(counts.items()) if n > base.get(k, 0)]
    better = [] if partial else [(k, counts.get(k, 0), b) for k, b in sorted(base.items()) if counts.get(k, 0) < b]
    return worse, better

def shrink(base, counts):
    # --update: every count lowered to what the code has now, fixed entries dropped, nothing added
    return collections.Counter({k: min(n, counts.get(k, 0)) for k, n in base.items() if min(n, counts.get(k, 0)) > 0})

def summary(text):
    # GitHub's job summary, when running there
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as f: f.write(text + '\n')

def write_baseline(counts, version):
    lines = ['# clang-tidy findings of dm/host and dm/gfx per file and check (dm/tools/lint_c.py tidy; checks in .clang-tidy), the ratchet CI holds pull requests to. It only',
             '# shrinks: after fixing findings, python3 dm/tools/lint_c.py compdb && python3 dm/tools/lint_c.py tidy --update; a new finding is fixed, or silenced on its line with',
             f'# // NOLINT(<check>) and a reason. Never edit by hand to add. Made with {version}.',
             '# file\tcheck\tfindings']
    lines += [f'{f}\t{c}\t{n}' for (f, c), n in sorted(counts.items()) if n > 0]
    BASELINE.write_text('\n'.join(lines) + '\n')

def git(*a): return subprocess.run(['git', *a], cwd=REPO, capture_output=True, text=True)

def llvm_pin(text):
    # LLVM_VERSION of lint-c.yml as a tuple, or None
    m = re.search(r'^\s+LLVM_VERSION: (\d+)\.(\d+)\.(\d+)$', text, re.M)
    return tuple(map(int, m.groups())) if m else None

def against(rev, base):
    # the baseline may not gain entries or counts over REV's, unless LLVM_VERSION was raised since (a new LLVM finds other things: --rebaseline)
    old = git('show', f'{rev}:{BASELINE.relative_to(REPO).as_posix()}')
    if old.returncode: print(f'lint_c: no baseline at {rev}: nothing to compare'); return 0
    before, after = llvm_pin(git('show', f'{rev}:{WORKFLOW}').stdout), llvm_pin((REPO / WORKFLOW).read_text())
    if after is None: print(f'[RED] lint_c: no LLVM_VERSION in {WORKFLOW}'); return 1
    if before is not None and after > before: print(f'lint_c: LLVM_VERSION raised since {rev}: the baseline may be rewritten'); return 0
    was = parse_baseline(old.stdout)
    grown = [(k, n, was.get(k, 0)) for k, n in sorted(base.items()) if n > was.get(k, 0)]
    for (f, c), n, w in grown: print(f'::error file={BASELINE.relative_to(REPO).as_posix()}::baseline grew: {f} {c} {w} -> {n}')
    if grown: print(f'lint_c: the baseline gained {len(grown)} entries over {rev}: fix the new findings instead, or silence a false positive with // NOLINT(<check>) (it only shrinks)')
    return 1 if grown else 0

TEST_DIRS = ('dm/gfx/tests/', 'dm/gfx/tex/tests/', 'dm/host/tests/')

def untouched_tests(rev):
    # a function telling whether a source is a test this checkout has as REV has it; None when the change can move the findings of any source, or git cannot tell
    r = git('diff', '--name-only', rev)
    if r.returncode: print(f'lint_c: no diff against {rev}: checking every source'); return None
    changed = set(r.stdout.split('\n'))
    if changed & {'.clang-tidy', 'dm/tools/lint_c.py', BASELINE.relative_to(REPO).as_posix(), WORKFLOW}: return None
    shared = tuple(d for d in TEST_DIRS if any(c.startswith(d) and not c.endswith((*SOURCES, '.py', '/Makefile')) for c in changed))   # a header the folder's tests share
    return lambda f: (r := rel(f) or '').startswith(TEST_DIRS) and r not in changed and not (shared and r.startswith(shared))

def tidy(args):
    tool = llvm_tool('clang-tidy')
    version = re.search(r'LLVM version (\S+)', subprocess.run([tool, '--version'], capture_output=True, text=True).stdout)
    version = f'LLVM {version.group(1)}' if version else 'an unknown LLVM'
    dbf = DB_DIR / 'compile_commands.json'
    if not dbf.exists(): sys.exit(f'{dbf.relative_to(REPO)} is missing: run lint_c.py compdb first')
    if (args.update or args.rebaseline) and (args.files or isinstance(getattr(args, 'changed_since', None), str)):
        sys.exit('--update and --rebaseline write the whole baseline: run them without files and without --changed-since')
    db_entries = json.loads(dbf.read_text())
    entry_by_file = {e['file']: e for e in db_entries}
    files = [e['file'] for e in db_entries]
    if args.files: files = [str((REPO / f).resolve()) for f in args.files]
    cache_dir = getattr(args, 'cache_dir', None)
    if not isinstance(cache_dir, (str, os.PathLike)): cache_dir = None
    found = set()
    hits = 0
    to_run = []
    meta_by_file = {}
    sha_memo = {}
    if cache_dir:
        cfg_sha = file_sha256(str(REPO / '.clang-tidy'), sha_memo) or ''
        sdk_id = sdk_identity()
        for f in files:
            entry = entry_by_file.get(f)
            if entry is not None:
                meta = cache_meta(version, entry, cfg_sha, sdk_id)
                meta_by_file[f] = meta
                cached = cache_load(cache_dir, f, meta, sha_memo)
                if cached is not None:
                    found.update(cached)
                    hits += 1
                    continue
            to_run.append(f)
    else:
        to_run = list(files)
    since = getattr(args, 'changed_since', None)
    untouched = untouched_tests(since) if isinstance(since, str) else None
    skipped = [f for f in to_run if untouched(f)] if untouched else []
    if skipped:
        left_out = set(skipped); to_run = [f for f in to_run if f not in left_out]
        print(f'lint_c: left out {len(skipped)} test sources unchanged since {since}', flush=True)
    done = hits
    if cache_dir:
        print(f'lint_c cache: {hits} hits, {len(to_run)} misses (of {len(files)} sources)', flush=True)

    sha_lock = threading.Lock()

    def run_and_cache(f):
        f, out = tidy_one(tool, f)
        if cache_dir and f in meta_by_file and f in entry_by_file and not any(is_compile_error(o) for o in out):
            cache_save(cache_dir, f, entry_by_file[f], meta_by_file[f], out, sha_memo, sha_lock)
        return f, out

    with concurrent.futures.ThreadPoolExecutor(args.jobs) as ex:
        futs = [ex.submit(run_and_cache, f) for f in order_files(to_run)]
        for fut in concurrent.futures.as_completed(futs):
            f, out = fut.result()
            done += 1
            found.update(out)   # a header's finding comes once from every source that includes it
            print(f'[{done}/{len(files)}] {rel(f)}: {sum(1 for o in out if o[0] == rel(f))} findings', flush=True)
    found = sorted(found)
    counts = collections.Counter((f, c) for f, _, _, c, _ in found)
    compile_errors = any(is_compile_error(o) for o in found)
    if args.report:
        pathlib.Path(args.report).write_text(''.join(f'{f}:{l}:{c}: {msg} [{chk}]\n' for f, l, c, chk, msg in found))
    print(f'{version}: {len(found)} findings in {len({f for f, _ in counts})} files, {len(counts)} file/check pairs')
    if args.rebaseline:
        if not compile_errors:
            write_baseline(counts, version); print(f'wrote {BASELINE.relative_to(REPO)}'); return 0
        print('lint_c: refusing --rebaseline because some sources failed to compile')
    base = read_baseline()
    made = baseline_llvm(BASELINE.read_text()) if BASELINE.exists() else None
    if made and made.split('.')[0] != version.removeprefix('LLVM ').split('.')[0]:
        print(f'::warning::the baseline was made with LLVM {made}, this is {version}: another major version finds other things')
    if args.update:
        if not compile_errors:
            shrunk = shrink(base, counts)
            write_baseline(shrunk, f'LLVM {made}' if made else version)
            print(f'lint_c: baseline {sum(base.values())} -> {sum(shrunk.values())} findings'); base = shrunk
        else:
            print('lint_c: refusing --update because some sources failed to compile')
    worse, better = compare(counts, base, partial=bool(args.files or skipped) or compile_errors)
    md = []
    for (f, c), n, b in worse:
        print(f'{f}: {c}: {n} findings, the baseline has {b}')
        md.append(f'- `{f}` {c}: {n} findings, the baseline has {b}')
        for ff, l, col, cc, msg in found:   # each finding of the pair, annotated on its line: which of them is new, counts cannot tell
            if ff == f and cc == c: print(f'::error file={f},line={l},col={col}::{msg} [{c}] ({n} in this file, the baseline has {b})'); md.append(f'  - line {l}: {msg}')
    for (f, c), n, b in better:
        print(f'::error file={f}::{c}: {n} findings, the baseline still has {b}: shrink it (python3 dm/tools/lint_c.py tidy --update)')
    line = f'baseline {sum(base.values())} findings; {len(worse)} file/check pairs above it, {len(better)} below it'
    print(line)
    summary(f'### clang-tidy ({version})\n\n{len(found)} findings, {line}.'
            + ('\n\nNew findings (fix them, or silence a false positive on its line with `// NOLINT(<check>)` and a reason):\n\n' + '\n'.join(md) if worse else '')
            + (f'\n\n{len(better)} file/check pairs are below the baseline: `python3 dm/tools/lint_c.py tidy --update` shrinks it.' if better else ''))
    rc = 1 if worse or better or compile_errors else 0
    if args.against: rc |= against(args.against, base)
    return rc

def main():
    ap = argparse.ArgumentParser(description='C and Objective-C lint of dm/host and dm/gfx (clang-tidy with a ratchet baseline)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('compdb'); p.add_argument('--game', default=os.environ.get('GAME') or DEFAULT_GAME)
    p = sub.add_parser('tidy')
    g = p.add_mutually_exclusive_group()
    g.add_argument('--update', action='store_true', help='shrink the baseline to the findings the code still has')
    g.add_argument('--rebaseline', action='store_true', help='write every current finding (only after raising LLVM_VERSION)')
    p.add_argument('--against', metavar='REV', help='also fail when the baseline grew over the one at REV')
    p.add_argument('--changed-since', metavar='REV', help='leave out the test sources unchanged since REV that the cache does not cover')
    p.add_argument('--report'); p.add_argument('--cache-dir', help='directory for per-TU clang-tidy cache')
    p.add_argument('-j', '--jobs', type=int, default=os.cpu_count())
    p.add_argument('files', nargs='*')
    a = ap.parse_args()
    if a.cmd == 'compdb': compdb(a.game); return 0
    return tidy(a)

if __name__ == '__main__':
    sys.exit(main())
