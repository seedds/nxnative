#!/usr/bin/env python3
"""Run GitHub Actions CI checks locally before pushing.

Inspects changed files against a base revision (default: origin/main, plus
working-tree and untracked changes) and runs only the matching CI workflows:
  docs         dm/tools/tests/test_docs.py (when only docs changed)
  lint-python  dm/tools/lint_python.py (ruff + pyright ratchet)
  tool-tests   dm/gfx/tests/test_kpka.py + dm/tools/run_tool_tests.py
  gui          swift test --package-path gui + MAKE_DMG=0 /bin/bash ./gui/build_app.sh
  lint-c       dm/tools/lint_c.py compdb + tidy (clang-tidy ratchet)
  host-tests   dm/host/tests, CPU texture tests, CPU-only dm/gfx/tests, TSan targets
  sanitizers   registration-asan, yaz0-asan, host ASan/UBSan/TSan, texture ASan
  build        Metal lock check, Mac host (NVN/Vulkan/OpenGL), gfx test compile, iOS compile
  ios-build    dm/ios/tools/build_smoke.py (XcodeGen + unsigned iOS link)

Examples:
  python3 scripts/check_ci.py                  # run checks for current diff vs origin/main
  python3 scripts/check_ci.py --dry-run        # show selected jobs and commands only
  python3 scripts/check_ci.py --fast           # skip sanitizers/build/ios-build while iterating
  python3 scripts/check_ci.py --all            # run every CI job
  python3 scripts/check_ci.py --jobs lint-python,tool-tests
  python3 scripts/check_ci.py --install-hook   # install git pre-push hook
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import fnmatch
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
TESTS_YML = REPO / '.github/workflows/tests.yml'
GFX_TESTS_MK = REPO / 'dm/gfx/tests/Makefile'

DEFAULT_GAME = '010015100B514000'
DEFAULT_BUILD_PROFILES = ('010015100B514000', '0100535012974000', '010014E00DB56000')
HOOK_MARKER = '# nxnative-check-ci-pre-push'

ALL_JOBS = ('lint-python', 'tool-tests', 'gui', 'lint-c', 'host-tests', 'sanitizers', 'build', 'ios-build')
VALID_JOBS = ('docs', *ALL_JOBS)

LINT_PY_PATTERNS = (
    '*.py',
    'pyproject.toml',
    '.github/requirements/lint.txt',
    '.github/workflows/lint-python.yml',
    'dm/tools/lint_python_baseline.tsv',
)
C_SOURCE_EXTS = ('.c', '.m', '.mm', '.cpp')
LINT_C_SKIP = ('dm/third_party/', 'dm/host/gen/', 'dm/gfx/nvn/include/')
PREWARM_MANIFEST_RE = re.compile(r'dm/games/[0-9A-Fa-f]{16}/pso_manifest\.tsv\.gz')
# Git sets these inside hooks (e.g. pre-push); strip them before running child tools/tests so temp git repos do not hit the outer repo.
GIT_HOOK_ENV_VARS = (
    'GIT_DIR',
    'GIT_WORK_TREE',
    'GIT_INDEX_FILE',
    'GIT_COMMON_DIR',
    'GIT_OBJECT_DIRECTORY',
    'GIT_ALTERNATE_OBJECT_DIRECTORIES',
    'GIT_PREFIX',
    'GIT_IMPLICIT_WORK_TREE',
    'GIT_CONFIG',
    'GIT_CONFIG_PARAMETERS',
    'GIT_CONFIG_COUNT',
)


@dataclass
class Step:
    label: str
    cmd: list[str]
    cwd: Path = REPO
    env: dict[str, str | None] | None = None


def match_any(path: str, patterns: tuple[str, ...]) -> bool:
    for pat in patterns:
        if pat.endswith('/*') and path.startswith(pat[:-1]):
            return True
        if fnmatch.fnmatch(path, pat):
            return True
    return False


def is_lint_c_path(path: str) -> bool:
    if path in ('.clang-tidy', 'dm/tools/lint_c.py', 'dm/tools/lint_c_baseline.tsv', '.github/workflows/lint-c.yml'):
        return True
    if path.startswith('dm/host/'):
        return True
    if path.startswith('dm/gfx/'):
        if path.endswith(('.c', '.h', '.m', '.mm', '.cpp')):
            return True
        if Path(path).name == 'Makefile':
            return True
    return False


def is_lint_c_source(path: str) -> bool:
    return (
        path.startswith(('dm/host/', 'dm/gfx/'))
        and not path.startswith(LINT_C_SKIP)
        and path.endswith(C_SOURCE_EXTS)
        and (REPO / path).is_file()
    )


def is_host_or_gfx_code(path: str) -> bool:
    if path in ('.github/workflows/tests.yml',):
        return True
    if path.startswith(('dm/host/', 'dm/sanitizers/')):
        return True
    if path.startswith('dm/gfx/'):
        # Python-only shader/tool edits under dm/gfx/tools do not compile into the C/ObjC host tests.
        if path.startswith('dm/gfx/tools/') and path.endswith('.py'):
            return False
        return True
    return False


def is_prewarm_manifest(path: str) -> bool:
    return bool(PREWARM_MANIFEST_RE.fullmatch(path))


def is_build_path(path: str, profiles: tuple[str, ...]) -> bool:
    if is_host_or_gfx_code(path) or path.startswith('dm/ios/'):
        return True
    if path == 'dm/gfx/tools/own_compilers.py':
        return True
    return any(path == f'dm/games/{g}/game.tsv' for g in profiles)


def is_docs_path(path: str) -> bool:
    return path.startswith('docs/') or path.endswith('.md')


def is_tool_tests_path(path: str) -> bool:
    if is_prewarm_manifest(path):
        return False
    if path.endswith('.py'):
        return True
    if path in ('pyproject.toml', 'README.md', 'AGENTS.md', '.clang-tidy'):
        return True
    if path.startswith(('dm/games/', 'dm/tools/', 'dm/gfx/', 'dm/host/', 'dm/ios/', 'dm/mac/', 'scripts/', '.github/')):
        return True
    return False


def select_jobs(
    changed: list[str],
    *,
    fast: bool = False,
    full: bool = False,
    profiles: tuple[str, ...] = DEFAULT_BUILD_PROFILES,
) -> list[str]:
    """Choose the CI jobs that a list of repo-relative changed paths can affect."""
    want: set[str] = set()
    for p in changed:
        if match_any(p, LINT_PY_PATTERNS):
            want.add('lint-python')
        if is_lint_c_path(p):
            want.add('lint-c')
        if is_tool_tests_path(p):
            want.add('tool-tests')
        elif is_docs_path(p):
            want.add('docs')
        if is_host_or_gfx_code(p):
            want.add('host-tests')
            if not fast:
                want.add('sanitizers')
        if is_build_path(p, profiles) and not fast:
            want.add('build')
        if not fast and (p.startswith('dm/ios/') or p == '.github/workflows/tests.yml' or (full and is_host_or_gfx_code(p))):
            want.add('ios-build')
        if p.startswith('gui/') or p == '.github/workflows/gui-release.yml':
            want.add('gui')
    if 'tool-tests' in want:
        want.discard('docs')
    return [j for j in VALID_JOBS if j in want]


def fast_lint_c_files(changed: list[str]) -> list[str] | None:
    """When only compilable C/ObjC sources under dm/host or dm/gfx changed, return them for partial tidy."""
    c_paths = [p for p in changed if is_lint_c_path(p)]
    if not c_paths:
        return None
    if all(is_lint_c_source(p) for p in c_paths):
        return sorted(set(c_paths))
    return None


def parse_tests_yml(text: str) -> tuple[str, tuple[str, ...], list[str]]:
    """Read GAME, the three Mac host profiles, and the CPU-only gfx test list from tests.yml."""
    m_game = re.search(r'^\s+GAME:\s*([0-9A-Fa-f]{16})\b', text, re.M)
    game = m_game.group(1) if m_game else DEFAULT_GAME

    m_prof = re.search(r'for g in ([0-9A-Fa-f ]+); do', text)
    profiles = tuple(m_prof.group(1).split()) if m_prof else DEFAULT_BUILD_PROFILES

    m_tests = re.search(r'^\s+tests="([^"]+)"', text, re.M)
    if not m_tests:
        raise ValueError(f'Could not find CPU-only gfx tests="..." list in {TESTS_YML}')
    cpu_gfx = m_tests.group(1).split()
    return game, profiles, cpu_gfx


def parse_gfx_test_targets(makefile_text: str) -> list[str]:
    return sorted(set(re.findall(r'^(t_[a-z0-9_]+):', makefile_text, re.M)))


def git_run(*args: str, repo: Path = REPO) -> subprocess.CompletedProcess[str]:
    return subprocess.run(['git', *args], cwd=repo, capture_output=True, text=True)


def resolve_base(requested: str | None, repo: Path = REPO) -> str | None:
    candidates = [requested] if requested else ['origin/main', 'main', 'HEAD~1']
    for ref in candidates:
        if ref and git_run('rev-parse', '--verify', '--quiet', f'{ref}^{{commit}}', repo=repo).returncode == 0:
            return ref
    return None


def changed_files(
    base: str | None,
    *,
    staged_only: bool = False,
    committed_only: bool = False,
    repo: Path = REPO,
) -> list[str]:
    files: set[str] = set()
    if staged_only:
        r = git_run('diff', '--name-only', '--cached', repo=repo)
        if r.returncode == 0:
            files.update(line.strip() for line in r.stdout.splitlines() if line.strip())
        return sorted(files)

    if committed_only:
        if not base:
            return []
        r = git_run('diff', '--name-only', f'{base}...HEAD', repo=repo)
        if r.returncode == 0:
            files.update(line.strip() for line in r.stdout.splitlines() if line.strip())
        return sorted(files)

    cmds: list[tuple[str, ...]] = [
        ('diff', '--name-only'),
        ('diff', '--name-only', '--cached'),
        ('ls-files', '--others', '--exclude-standard'),
    ]
    if base:
        cmds.insert(0, ('diff', '--name-only', f'{base}...HEAD'))
    for cmd in cmds:
        r = git_run(*cmd, repo=repo)
        if r.returncode == 0:
            files.update(line.strip() for line in r.stdout.splitlines() if line.strip())
    return sorted(files)


def python_has_modules(python_bin: str, modules: tuple[str, ...]) -> bool:
    code = '; '.join(f'import {m}' for m in modules)
    try:
        r = subprocess.run([python_bin, '-c', code], capture_output=True, text=True, timeout=15)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def volume_pythons(subdirs: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    vols = Path('/Volumes')
    try:
        entries = sorted(vols.iterdir()) if vols.is_dir() else []
    except OSError:
        return out
    for vol in entries:
        for sub in subdirs:
            p = vol / sub
            try:
                if p.exists():
                    out.append(str(p))
            except OSError:
                continue
    return out


def find_lint_python(explicit: str | None = None) -> str | None:
    candidates: list[str] = []
    for raw in (explicit, os.environ.get('LINT_PYTHON')):
        if raw:
            candidates.append(raw)
    candidates.append(sys.executable)
    candidates.extend(volume_pythons(('lint-venv/bin/python3', 'lint-venv/bin/python', 'venv/bin/python3', 'venv/bin/python')))
    seen: set[str] = set()
    for c in candidates:
        if c in seen:
            continue
        seen.add(c)
        if python_has_modules(c, ('ruff', 'pyright')):
            return c
    return None


def find_tool_python(lint_python: str | None) -> str:
    if lint_python:
        return lint_python
    for p in volume_pythons(('venv/bin/python3', 'venv/bin/python')):
        if python_has_modules(p, ('lz4', 'capstone', 'fonttools')):
            return p
    return sys.executable


def build_job_steps(
    job: str,
    *,
    game: str,
    profiles: tuple[str, ...],
    cpu_gfx: list[str],
    all_gfx_targets: list[str],
    parallel: int,
    base: str | None,
    lint_python: str | None,
    tool_python: str,
    partial_c_files: list[str] | None = None,
    ios_smoke_dir: Path | None = None,
) -> list[Step]:
    j = f'-j{parallel}'
    if job == 'docs':
        return [Step('Docs and link checks', [tool_python, '-m', 'unittest', 'dm/tools/tests/test_docs.py'])]

    if job == 'lint-python':
        py = lint_python or '<lint-venv>/bin/python3'
        cmd = [py, 'dm/tools/lint_python.py']
        if base:
            cmd += ['--against', base]
        return [Step('ruff and pyright ratchet', cmd)]

    if job == 'tool-tests':
        xlate = str(REPO / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate')
        tool_env: dict[str, str | None] = {
            'DM_GAME': game,
            'DMSH_TEST_XLATE': xlate,
            'DOTNET_ROLL_FORWARD': os.environ.get('DOTNET_ROLL_FORWARD', 'Major'),
        }
        steps: list[Step] = []
        if sys.platform == 'darwin' and shutil.which('xcrun'):
            # Clear any poisoned $TMPDIR/xcrun_db (e.g. a prior sandboxed xcrun call that hit EPERM on
            # cryptexd's MetalToolchain mount) and mount MetalToolchain once before parallel workers run.
            steps.append(Step('Warm Metal toolchain', ['xcrun', '--kill-cache', '-sdk', 'macosx', 'metal', '--version']))
        steps.extend([
            Step('test_kpka (without DM_GAME)', [tool_python, 'dm/gfx/tests/test_kpka.py'], env={'DM_GAME': None}),
            Step('Python tool, iOS, and gfx tests', [tool_python, 'dm/tools/run_tool_tests.py', '-j', str(parallel)], env=tool_env),
        ])
        return steps

    if job == 'gui':
        return [
            Step('Swift GUI unit tests', ['swift', 'test', '--package-path', 'gui']),
            Step('GUI app bundle build (/bin/bash 3.2)', ['/bin/bash', './gui/build_app.sh'], env={'MAKE_DMG': '0'}),
        ]

    if job == 'lint-c':
        tidy_cmd = [sys.executable, 'dm/tools/lint_c.py', 'tidy', '-j', str(parallel)]
        if base and not partial_c_files:
            tidy_cmd += ['--against', base]
        if partial_c_files:
            tidy_cmd += partial_c_files
        label = f'clang-tidy (fast: {len(partial_c_files)} changed sources)' if partial_c_files else 'clang-tidy ratchet'
        return [
            Step('Compile database (compdb)', [sys.executable, 'dm/tools/lint_c.py', 'compdb', '--game', game]),
            Step(label, tidy_cmd),
        ]

    if job == 'host-tests':
        gfx_dir = REPO / 'dm/gfx/tests'
        steps = [
            Step('Host unit tests', ['make', '-C', 'dm/host/tests', f'GAME={game}', j, 'run']),
            Step('Host TSan (audio, HID, memory)', ['make', '-C', 'dm/host/tests', f'GAME={game}', j, 'tsan', 'memory-tsan']),
            Step('Thermal cap and TSan', ['make', '-C', 'dm/gfx/tests', f'GAME={game}', j, 'check_t_thermal', 'thermal-tsan']),
            Step('Build CPU texture tests', ['make', '-C', 'dm/gfx/tex/tests', 't_tex']),
            Step('Run CPU texture tests', ['./dm/gfx/tex/tests/t_tex']),
            Step('Build t_perf_order', ['make', f'GAME={game}', j, 't_perf_order'], cwd=gfx_dir),
            Step('Run t_perf_order --cpu', ['./t_perf_order', '--cpu'], cwd=gfx_dir),
            Step('check_t_gpuarchiver', ['make', 'check_t_gpuarchiver'], cwd=gfx_dir),
            Step('perf-order-tsan', ['make', f'GAME={game}', j, 'perf-order-tsan'], cwd=gfx_dir),
            Step('dirty-slot TSan', ['make', f'GAME={game}', j, 'tsan-dirty-init', 'tsan-dirty-reuse'], cwd=gfx_dir),
            Step('present-history-tsan', ['make', f'GAME={game}', j, 'present-history-tsan'], cwd=gfx_dir),
            Step(f'Build {len(cpu_gfx)} CPU-only gfx tests', ['make', f'GAME={game}', j, *cpu_gfx], cwd=gfx_dir),
        ]
        for t in cpu_gfx:
            steps.append(Step(f'Run {t}', [f'./{t}'], cwd=gfx_dir))
        steps.append(Step('OpenGL imports and EGL CPU checks', ['make', '-C', 'dm/gfx/tests', f'GAME={game}', 'gl-imports-cpu']))
        return steps

    if job == 'sanitizers':
        return [
            Step('Registration sections (ASan/UBSan)', ['make', '-C', 'dm/gfx/tests', f'GAME={game}', 'registration-asan']),
            Step('Yaz0 decoder (ASan/UBSan)', ['make', '-C', 'dm/gfx/tests', 'yaz0-asan']),
            Step('Host unit tests (ASan/UBSan)', ['make', '-C', 'dm/host/tests', f'GAME={game}', j, 'asan']),
            Step('CPU texture tests (ASan/UBSan)', ['make', '-C', 'dm/gfx/tex/tests', 'asan']),
            Step('Host threaded tests (TSan)', ['make', '-C', 'dm/host/tests', f'GAME={game}', j, 'tsan-threads']),
        ]

    if job == 'build':
        steps = [Step('Metal compiler lock check', [sys.executable, 'dm/gfx/tools/own_compilers.py', '--check-metal'])]
        for g in profiles:
            steps.append(Step(f'Build Mac dmhost ({g})', ['make', '-C', 'dm/host', f'GAME={g}', j, 'dmhost']))
        steps.append(Step(f'Compile all {len(all_gfx_targets)} gfx tests', ['make', '-C', 'dm/gfx/tests', f'GAME={game}', j, *all_gfx_targets]))
        steps.append(Step('iOS host sources compile check', [sys.executable, 'dm/ios/tools/compile_check.py'], env={'GAME': game}))
        return steps

    if job == 'ios-build':
        out_dir = str(ios_smoke_dir) if ios_smoke_dir else '<tmp>/ios-smoke'
        return [Step('Unsigned iOS smoke build', [sys.executable, 'dm/ios/tools/build_smoke.py', '--output', out_dir], env={'GAME': game})]

    raise ValueError(f'Unknown job: {job}')


def format_cmd(step: Step) -> str:
    prefix = ''
    if step.env:
        parts = [f'{k}={shlex.quote(v)}' if v is not None else f'-u {k}' for k, v in step.env.items()]
        prefix = 'env ' + ' '.join(parts) + ' '
    cwd = f'(cd {shlex.quote(str(step.cwd.relative_to(REPO)))} && ' if step.cwd != REPO else ''
    suffix = ')' if cwd else ''
    return f'{cwd}{prefix}{shlex.join(step.cmd)}{suffix}'


def run_step(step: Step) -> tuple[bool, float]:
    t0 = time.monotonic()
    env = os.environ.copy()
    for k in GIT_HOOK_ENV_VARS:
        env.pop(k, None)
    if step.env:
        for k, v in step.env.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    r = subprocess.run(step.cmd, cwd=step.cwd, env=env)
    return r.returncode == 0, time.monotonic() - t0


def install_pre_push_hook(*, force: bool = False, repo: Path = REPO) -> int:
    r = git_run('rev-parse', '--git-path', 'hooks/pre-push', repo=repo)
    if r.returncode != 0:
        print(f'[RED] check_ci: cannot locate git hooks directory: {r.stderr.strip()}', file=sys.stderr)
        return 1
    hook = Path(r.stdout.strip())
    if not hook.is_absolute():
        hook = (repo / hook).resolve()
    hook.parent.mkdir(parents=True, exist_ok=True)
    if hook.exists() and HOOK_MARKER not in hook.read_text(errors='replace') and not force:
        print(f'[RED] check_ci: {hook} already exists (not managed by check_ci.py); pass --force to replace', file=sys.stderr)
        return 1
    unset_vars = ' '.join(GIT_HOOK_ENV_VARS)
    body = (
        '#!/usr/bin/env bash\n'
        f'{HOOK_MARKER}\n'
        'set -euo pipefail\n'
        'ROOT="$(git rev-parse --show-toplevel)"\n'
        f'unset {unset_vars}\n'
        'if [[ ! -f "$ROOT/scripts/check_ci.py" ]]; then\n'
        '    exit 0\n'
        'fi\n'
        'echo "[pre-push] Running local CI checks (skip with: git push --no-verify)"\n'
        'exec python3 "$ROOT/scripts/check_ci.py" --committed --base origin/main\n'
    )
    hook.write_text(body)
    hook.chmod(0o755)
    print(f'Installed pre-push hook at {hook}')
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description='Run GitHub Actions CI checks locally before pushing.')
    ap.add_argument('--base', help='Git base ref for diff detection and ratchet --against checks (default: origin/main)')
    ap.add_argument('--staged', action='store_true', help='Inspect only staged files instead of base...HEAD + working tree')
    ap.add_argument('--committed', action='store_true', help='Inspect only committed changes (base...HEAD), ignoring working-tree edits')
    ap.add_argument('--all', action='store_true', help='Run every CI job regardless of changed files')
    ap.add_argument('--jobs', '-J', help=f'Comma-separated list of jobs to run ({", ".join(VALID_JOBS)})')
    ap.add_argument('--fast', action='store_true', help='Skip sanitizers/build/ios-build; run partial clang-tidy when only C/ObjC sources changed')
    ap.add_argument('--full', action='store_true', help='Also run ios-build when dm/host or dm/gfx changed')
    ap.add_argument('-j', '--parallel', type=int, default=os.cpu_count() or 4, help='Parallelism for make, clang-tidy, and tool tests')
    ap.add_argument('--game', default=os.environ.get('GAME'), help=f'Game profile ID for host/gfx tests (default: {DEFAULT_GAME})')
    ap.add_argument('--lint-python', help='Python binary with .github/requirements/lint.txt installed (default: LINT_PYTHON or auto-detect)')
    ap.add_argument('-k', '--keep-going', action='store_true', help='Run all selected jobs even after a failure')
    ap.add_argument('-n', '--dry-run', action='store_true', help='Print selected jobs and commands without running them')
    ap.add_argument('--install-hook', action='store_true', help='Install a git pre-push hook that runs this script')
    ap.add_argument('--force', action='store_true', help='With --install-hook, overwrite an existing non-nxnative pre-push hook')
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.install_hook:
        return install_pre_push_hook(force=args.force)

    yml_game, profiles, cpu_gfx = parse_tests_yml(TESTS_YML.read_text())
    game = args.game or yml_game
    all_gfx_targets = parse_gfx_test_targets(GFX_TESTS_MK.read_text())
    base = resolve_base(args.base)

    changed: list[str] = []
    if args.jobs:
        jobs = [j.strip() for j in args.jobs.split(',') if j.strip()]
        bad = [j for j in jobs if j not in VALID_JOBS]
        if bad:
            print(f'[RED] check_ci: unknown job(s): {", ".join(bad)} (valid: {", ".join(VALID_JOBS)})', file=sys.stderr)
            return 2
    elif args.all:
        jobs = list(ALL_JOBS)
    else:
        changed = changed_files(base, staged_only=args.staged, committed_only=args.committed)
        jobs = select_jobs(changed, fast=args.fast, full=args.full, profiles=profiles)

    if not jobs:
        print(f'check_ci: no changed files matching CI workflows (base={base or "none"})')
        return 0

    lint_python = find_lint_python(args.lint_python) if ('lint-python' in jobs or 'tool-tests' in jobs) else None
    tool_python = find_tool_python(lint_python)
    if 'lint-python' in jobs and not lint_python and not args.dry_run:
        print(
            '[RED] check_ci: no Python venv with ruff and pyright found.\n'
            'Create one on your external drive (matching CI Python 3.14):\n'
            '  uv venv --python 3.14 /Volumes/<drive>/lint-venv\n'
            '  uv pip install --python /Volumes/<drive>/lint-venv/bin/python -r .github/requirements/lint.txt\n'
            'Then re-run (or pass --lint-python / set LINT_PYTHON).',
            file=sys.stderr,
        )
        return 1

    if 'ios-build' in jobs and not args.dry_run and not shutil.which('xcodegen'):
        print('[RED] check_ci: xcodegen not found (brew install xcodegen)', file=sys.stderr)
        return 1

    partial_c = fast_lint_c_files(changed) if (args.fast and 'lint-c' in jobs and not args.all and not args.jobs) else None

    print(f'check_ci: base={base or "none"}  jobs={", ".join(jobs)}')
    if changed:
        preview = ', '.join(changed[:8]) + (f', ... (+{len(changed) - 8} more)' if len(changed) > 8 else '')
        print(f'check_ci: {len(changed)} changed file(s): {preview}')
    if lint_python and ('lint-python' in jobs or 'tool-tests' in jobs):
        print(f'check_ci: lint/tool python: {lint_python}')
    if partial_c:
        print('check_ci: --fast partial clang-tidy (does not detect shrunk baseline entries; run without --fast before push)')

    t_all = time.monotonic()
    results: list[tuple[str, bool, float]] = []
    with tempfile.TemporaryDirectory(prefix='nxnative-check-ci-') as tmp:
        ios_dir = Path(tmp) / 'ios-smoke'
        for job in jobs:
            steps = build_job_steps(
                job,
                game=game,
                profiles=profiles,
                cpu_gfx=cpu_gfx,
                all_gfx_targets=all_gfx_targets,
                parallel=args.parallel,
                base=base,
                lint_python=lint_python,
                tool_python=tool_python,
                partial_c_files=partial_c if job == 'lint-c' else None,
                ios_smoke_dir=ios_dir if job == 'ios-build' else None,
            )
            print(f'\n=== [{job}] ({len(steps)} step{"s" if len(steps) != 1 else ""}) ===', flush=True)
            if args.dry_run:
                for step in steps:
                    print(f'  [{step.label}] {format_cmd(step)}')
                results.append((job, True, 0.0))
                continue

            t_job = time.monotonic()
            ok = True
            for step in steps:
                print(f'--> {step.label}: {format_cmd(step)}', flush=True)
                step_ok, dt = run_step(step)
                if not step_ok:
                    print(f'[RED] [{job}] failed at "{step.label}" ({dt:.1f}s)', file=sys.stderr, flush=True)
                    ok = False
                    break
                print(f'    ok ({dt:.1f}s)', flush=True)
            results.append((job, ok, time.monotonic() - t_job))
            if not ok and not args.keep_going:
                break

    total_dt = time.monotonic() - t_all
    print('\n=== check_ci summary ===')
    for job, ok, dt in results:
        status = 'DRY-RUN' if args.dry_run else ('PASS' if ok else 'FAIL')
        print(f'  {status:7s}  {job:12s}  {dt:6.1f}s')
    failed = [j for j, ok, _ in results if not ok]
    print(f'Total: {len(results)} job(s) in {total_dt:.1f}s, {len(failed)} failed')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
