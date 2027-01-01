#!/usr/bin/env python3
"""Run GitHub Actions CI checks locally before pushing.

Inspects changed files against a base revision (default: origin/main, plus
working-tree and untracked changes) and runs only the matching CI workflows,
narrowing tool-tests and skipping redundant work where path rules allow:
  docs         dm/tools/tests/test_docs.py (when only docs or game notes changed)
  lint-python  dm/tools/lint_python.py (ruff + pyright ratchet)
  tool-tests   focused Python/profile checks, or full test_kpka + run_tool_tests.py
  gui          swift test + test_gui_app.py + MAKE_DMG=0 /bin/bash ./gui/build_app.sh
  lint-c       dm/tools/lint_c.py compdb + cached clang-tidy ratchet
  host-tests   dm/host/tests, CPU texture tests, parallel CPU-only dm/gfx/tests, TSan targets
  sanitizers   registration-asan, yaz0-asan, host ASan/UBSan/TSan, texture ASan
  build        Metal lock check, Mac host (NVN/Vulkan/OpenGL), remaining gfx tests, iOS compile
  ios-build    dm/ios/tools/build_smoke.py (XcodeGen + unsigned iOS link)

Examples:
  python3 scripts/check_ci.py                  # run narrowed checks for current diff vs origin/main
  python3 scripts/check_ci.py --dry-run        # show selected jobs and commands only
  python3 scripts/check_ci.py --fast           # skip sanitizers/build/ios-build while iterating
  python3 scripts/check_ci.py --full           # full tool-tests + ios-build for host/gfx changes
  python3 scripts/check_ci.py --all            # run every CI job
  python3 scripts/check_ci.py --jobs lint-python,tool-tests
  python3 scripts/check_ci.py --install-hook   # install git pre-push hook
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
from dataclasses import dataclass, field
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
from typing import Literal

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
LINT_C_EXTS = ('.c', '.h', '.m', '.mm', '.cpp', '.inc')
C_COMPILE_EXTS = ('.c', '.h', '.m', '.mm', '.cpp', '.hpp', '.S', '.inc', '.metal')
NON_CODE_NAMES = frozenset({'.gitignore', 'LICENSE'})
LINT_C_SKIP = ('dm/third_party/', 'dm/host/gen/', 'dm/gfx/nvn/include/')
PREWARM_MANIFEST_RE = re.compile(r'dm/games/[0-9A-Fa-f]{16}/pso_manifest\.tsv\.gz')
GAME_FILE_RE = re.compile(r'dm/games/([0-9A-Fa-f]{16})/(.+)')
TEST_FILE_RE = re.compile(r'dm/(?:tools|ios|gfx)/tests/test_[^/]+\.py')
TEST_HELPER_RE = re.compile(r'dm/(?:tools|ios|gfx)/tests/(?!test_)[^/]+\.py')
PY_TEST_DIRS = ('dm/tools/tests', 'dm/ios/tests', 'dm/gfx/tests')
NON_GFX_TEST_DIRS = ('dm/tools/tests', 'dm/ios/tests')
CHAIN_C_HEADERS = ('dm/gfx/nvn/dmsh_abi.h', 'dm/gfx/nvn/dmsh_chain.h')
C_INCLUDE_RE = re.compile(r'#\s*include\s*"([^"]+)"')
C_INVARIANT_TESTS = (
    'dm/tools/tests/test_architecture.py',
    'dm/tools/tests/test_docs.py',
    'dm/tools/tests/test_env_switches.py',
    'dm/tools/tests/test_usage.py',
)
METAL_WARM_IMPORTS = frozenset({'dmsh_build', 'dmsh_pch', 'pso_offline', 'own_compilers', 'host_msl'})
METAL_WARM_RE = re.compile(r"['\"]xcrun['\"]|['\"]metal['\"]|MetalToolchain|DMSH_TEST_XLATE")
METAL_WARM_EXEMPT = frozenset({'dm/tools/tests/test_check_ci.py', 'dm/tools/tests/test_ci_toolchain.py'})
PROD_GLOBS = (
    'scripts/*.py',
    'scripts/*.sh',
    'dm/tools/*.py',
    'dm/tools/patches/*.py',
    'dm/tools/*.sh',
    'dm/gfx/tools/*.py',
    'dm/gfx/tools/split/*.py',
    'dm/games/*.py',
    'dm/mac/*.py',
    'dm/ios/tools/*.py',
    'dm/ios/tools/*.sh',
    'dm/host/Makefile',
    'dm/gfx/tests/Makefile',
    'gui/*.py',
    'gui/*.sh',
)
WORKFLOW_TESTS: dict[str, tuple[str, ...]] = {
    'dm/games/settings.tsv': (
        'dm/tools/tests/test_docs.py',
        'dm/tools/tests/test_gui_app.py',
        'dm/tools/tests/test_launcher_settings.py',
        'dm/tools/tests/test_settings.py',
        'dm/ios/tests/test_launcher_storage.py',
    ),
    'dm/tools/impact_map.tsv': ('dm/tools/tests/test_usage.py',),
    'docs/env_switches.tsv': (
        'dm/tools/tests/test_env_switches.py',
        'dm/tools/tests/test_launcher_settings.py',
        'dm/tools/tests/test_player_env.py',
    ),
    'docs/launcher.schema.json': ('dm/tools/tests/test_launcher_settings.py',),
    'pyproject.toml': (
        'dm/tools/tests/test_coverage_report.py',
        'dm/tools/tests/test_lint_python.py',
    ),
    '.github/requirements/lint.txt': ('dm/tools/tests/test_lint_python.py',),
    '.github/workflows/lint-python.yml': ('dm/tools/tests/test_lint_python.py',),
    'dm/tools/lint_python_baseline.tsv': ('dm/tools/tests/test_lint_python.py',),
    '.clang-tidy': ('dm/tools/tests/test_lint_c.py',),
    '.github/workflows/lint-c.yml': ('dm/tools/tests/test_lint_c.py',),
    'dm/tools/lint_c_baseline.tsv': ('dm/tools/tests/test_lint_c.py',),
    '.github/requirements/coverage.txt': ('dm/tools/tests/test_coverage_report.py',),
    '.github/workflows/pr-areas.yml': ('dm/tools/tests/test_pr_areas.py',),
    '.github/workflows/issue-areas.yml': ('dm/tools/tests/test_issue_areas.py',),
    '.github/workflows/triage-report.yml': ('dm/tools/tests/test_triage_report.py',),
    '.github/workflows/fuzz.yml': ('dm/tools/tests/test_fuzz_corpus.py',),
    '.github/workflows/tests.yml': (
        'dm/tools/tests/test_check_ci.py',
        'dm/tools/tests/test_ci_toolchain.py',
        'dm/tools/tests/test_run_tool_tests.py',
    ),
}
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


@dataclass
class ToolTestPlan:
    mode: Literal['none', 'focused', 'full'] = 'none'
    files: list[str] = field(default_factory=list)
    profile_headers: list[str] = field(default_factory=list)
    include_kpka: bool = False
    warm_metal: bool = False


@dataclass
class CScope:
    """Which C/ObjC test suites a set of changed files can affect."""
    host_tests: bool = True
    gfx_tests: bool = True
    tex_tests: bool = True
    skip_third_party_ios: bool = False


def match_any(path: str, patterns: tuple[str, ...]) -> bool:
    for pat in patterns:
        if pat.endswith('/*') and path.startswith(pat[:-1]):
            return True
        if fnmatch.fnmatch(path, pat):
            return True
    return False


def is_lint_c_path(path: str) -> bool:
    if path in (
        '.clang-tidy',
        'dm/tools/lint_c.py',
        'dm/tools/lint_c_baseline.tsv',
        'dm/tools/gen_arm32_bridges.py',
        '.github/workflows/lint-c.yml',
        'dm/mac/min_os.mk',
    ):
        return True
    if is_docs_path(path) or Path(path).name in NON_CODE_NAMES:
        return False
    if path.startswith(('dm/host/', 'dm/gfx/')):
        if path.endswith(LINT_C_EXTS):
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
    if path in ('.github/workflows/tests.yml', 'dm/mac/min_os.mk', 'dm/tools/gen_arm32_bridges.py', 'dm/tools/arm32_xlate.c'):
        return True
    if is_docs_path(path) or Path(path).name in NON_CODE_NAMES:
        return False
    if path.startswith('dm/sanitizers/'):
        return True
    if path.startswith('dm/host/'):
        if path.startswith('dm/host/tests/') and path.endswith('.py'):
            return True
        return path.endswith(C_COMPILE_EXTS) or Path(path).name == 'Makefile'
    if path.startswith('dm/gfx/'):
        # Python/C#/fixture edits under dm/gfx/tools or dm/gfx/tests do not compile into the C/ObjC host/gfx binaries,
        # except host_msl.py which generates host_msl_gen.h for the host and gfx Makefiles.
        if path == 'dm/gfx/tools/host_msl.py':
            return True
        if path.startswith('dm/gfx/tools/'):
            return False
        return path.endswith(C_COMPILE_EXTS) or Path(path).name == 'Makefile'
    return False


def is_prewarm_manifest(path: str) -> bool:
    return bool(PREWARM_MANIFEST_RE.fullmatch(path))


def is_build_path(path: str, profiles: tuple[str, ...]) -> bool:
    if is_host_or_gfx_code(path):
        return True
    if path == 'dm/gfx/tools/own_compilers.py':
        return True
    return any(path == f'dm/games/{g}/game.tsv' for g in profiles)


def is_ios_build_path(path: str, *, full: bool = False) -> bool:
    if path in ('.github/workflows/tests.yml', 'dm/host/Makefile', 'dm/tools/gen_arm32_bridges.py', 'dm/gfx/tools/host_msl.py'):
        return True
    if is_docs_path(path) or Path(path).name in NON_CODE_NAMES:
        return False
    if path.startswith('dm/ios/') and not path.startswith('dm/ios/tests/'):
        return True
    return full and is_host_or_gfx_code(path)


def is_docs_path(path: str) -> bool:
    return path.startswith('docs/') or path.endswith('.md')


def is_c_host_or_gfx_path(path: str) -> bool:
    """True for C/ObjC/Metal/Makefile/sanitizer files that do not alter the shader-chain ABI/headers."""
    if is_docs_path(path) or Path(path).name in NON_CODE_NAMES:
        return False
    if path.endswith('.py') or path in CHAIN_C_HEADERS or path.startswith('dm/gfx/tests/rt_control_flow/'):
        return False
    if path.startswith('dm/sanitizers/'):
        return True
    if path.startswith(('dm/host/', 'dm/gfx/nvn/', 'dm/gfx/vk/', 'dm/gfx/gl/', 'dm/gfx/tex/', 'dm/gfx/msl/', 'dm/gfx/tests/')):
        return path.endswith(C_COMPILE_EXTS) or Path(path).name == 'Makefile'
    return path.startswith('dm/gfx/') and path.count('/') == 2 and path.endswith(C_COMPILE_EXTS)


def needs_third_party_ios_compile(changed: list[str] | None) -> bool:
    """Return True when iOS compile_check.py must also compile dm/third_party/*."""
    if changed is None:
        return True
    for p in changed:
        if p.startswith('dm/third_party/'):
            return True
        if p in ('dm/host/Makefile', 'dm/mac/min_os.mk', 'dm/ios/tools/compile_check.py', '.github/workflows/tests.yml'):
            return True
    return False


def _close_c_includes(seeds: set[str], prefix: str, repo: Path) -> set[str]:
    """Transitively collect repo-relative files under prefix reached by #include "..." from seeds."""
    repo_res = repo.resolve()
    search_roots = (repo_res / 'dm/host', repo_res / 'dm/gfx/nvn', repo_res / 'dm/gfx/tex')
    seen = set(seeds)
    stack = list(seeds)
    while stack:
        cur = stack.pop()
        p = repo_res / cur
        if not p.is_file():
            continue
        try:
            txt = p.read_text(errors='ignore')
        except OSError:
            continue
        for inc in C_INCLUDE_RE.findall(txt):
            for base in (p.parent, *search_roots):
                cand = (base / inc).resolve()
                if not cand.is_file():
                    continue
                try:
                    rel = cand.relative_to(repo_res).as_posix()
                except ValueError:
                    break
                if rel.startswith(prefix) and rel not in seen:
                    seen.add(rel)
                    stack.append(rel)
                break
    return seen


def _c_subsystem_boundaries(repo: Path = REPO) -> tuple[set[str], set[str], set[str]]:
    """Derive cross-directory C/ObjC boundaries from the test Makefiles and #include edges.

    Returns (gfx_host_deps, host_gfx_deps, tex_deps):
      gfx_host_deps: dm/host/* files reachable from dm/gfx/tests
      host_gfx_deps: dm/gfx/* files reachable from dm/host/tests
      tex_deps:      dm/gfx/* files reachable from dm/gfx/tex/tests
    """
    repo_res = repo.resolve()
    gfx_host_seeds: set[str] = set()
    host_gfx_seeds: set[str] = set()
    tex_seeds: set[str] = set()

    gmk_path = repo_res / 'dm/gfx/tests/Makefile'
    if gmk_path.is_file():
        gmk = gmk_path.read_text(errors='ignore')
        for m in re.findall(r'up2/host/([^\s:]+?)\.o\b', gmk):
            gfx_host_seeds.add('dm/host/' + m)
        for m in re.findall(r'\.\./\.\./host/([^\s:)]+)', gmk):
            if not m.startswith('gen/'):
                gfx_host_seeds.add('dm/host/' + m)
    for sub in ('dm/gfx', 'dm/gfx/nvn', 'dm/gfx/vk', 'dm/gfx/gl', 'dm/gfx/tex', 'dm/gfx/tests'):
        d = repo_res / sub
        if not d.is_dir():
            continue
        for p in d.iterdir():
            if not p.is_file() or p.suffix not in LINT_C_EXTS:
                continue
            try:
                txt = p.read_text(errors='ignore')
            except OSError:
                continue
            for inc in C_INCLUDE_RE.findall(txt):
                if 'host/' not in inc:
                    continue
                cand = (p.parent / inc).resolve()
                try:
                    rel = cand.relative_to(repo_res).as_posix()
                except ValueError:
                    continue
                if rel.startswith('dm/host/'):
                    gfx_host_seeds.add(rel)

    hmk_path = repo_res / 'dm/host/tests/Makefile'
    if hmk_path.is_file():
        hmk = hmk_path.read_text(errors='ignore')
        for m in re.findall(r'\.\./\.\./gfx/([^\s:)]+)', hmk):
            cand = repo_res / 'dm/gfx' / m
            if cand.is_file():
                host_gfx_seeds.add('dm/gfx/' + m)
    for sub in ('dm/host', 'dm/host/tests'):
        d = repo_res / sub
        if not d.is_dir():
            continue
        for p in d.iterdir():
            if not p.is_file() or p.suffix not in LINT_C_EXTS:
                continue
            try:
                txt = p.read_text(errors='ignore')
            except OSError:
                continue
            for inc in C_INCLUDE_RE.findall(txt):
                if 'gfx/' not in inc:
                    continue
                cand = (p.parent / inc).resolve()
                try:
                    rel = cand.relative_to(repo_res).as_posix()
                except ValueError:
                    continue
                if rel.startswith('dm/gfx/'):
                    host_gfx_seeds.add(rel)

    tmk_path = repo_res / 'dm/gfx/tex/tests/Makefile'
    if tmk_path.is_file():
        tmk = tmk_path.read_text(errors='ignore')
        for m in re.findall(r'(\.\./[^\s:)]+\.(?:[chm]|mm|cpp|inc))', tmk):
            cand = (tmk_path.parent / m).resolve()
            try:
                rel = cand.relative_to(repo_res).as_posix()
            except ValueError:
                continue
            if rel.startswith('dm/gfx/'):
                tex_seeds.add(rel)

    return (
        _close_c_includes(gfx_host_seeds, 'dm/host/', repo_res),
        _close_c_includes(host_gfx_seeds, 'dm/gfx/', repo_res),
        _close_c_includes(tex_seeds, 'dm/gfx/', repo_res),
    )


def select_c_scope(changed: list[str] | None, *, full: bool = False, repo: Path = REPO) -> CScope:
    """Narrow C/ObjC test suites to subsystems affected by changed files; fall back conservatively."""
    if full or not changed:
        return CScope()

    skip_tp = not needs_third_party_ios_compile(changed)
    if any(p.startswith('dm/games/') and p.endswith('/game.tsv') for p in changed):
        return CScope(host_tests=True, gfx_tests=True, tex_tests=True, skip_third_party_ios=skip_tp)
    c_changed = [p for p in changed if is_host_or_gfx_code(p)]
    if not c_changed:
        return CScope(skip_third_party_ios=skip_tp)

    gfx_host_deps, host_gfx_deps, tex_deps = _c_subsystem_boundaries(repo)
    host_tests = False
    gfx_tests = False
    tex_tests = False

    for p in c_changed:
        if p in ('.github/workflows/tests.yml', 'dm/mac/min_os.mk', 'dm/tools/gen_arm32_bridges.py', 'dm/host/Makefile') or p.startswith('dm/sanitizers/'):
            return CScope(host_tests=True, gfx_tests=True, tex_tests=True, skip_third_party_ios=skip_tp)
        if p == 'dm/tools/arm32_xlate.c' or p.startswith('dm/host/tests/'):
            host_tests = True
        elif p == 'dm/gfx/tools/host_msl.py' or p.startswith(('dm/gfx/msl/', 'dm/gfx/tests/')):
            gfx_tests = True
        elif p.startswith('dm/gfx/tex/tests/'):
            tex_tests = True
        elif p.startswith('dm/gfx/tex/'):
            tex_tests = True
            gfx_tests = True
            if p in host_gfx_deps:
                host_tests = True
        elif p.startswith('dm/host/'):
            host_tests = True
            if p in gfx_host_deps:
                gfx_tests = True
            if p in tex_deps:
                tex_tests = True
        elif p.startswith('dm/gfx/'):
            gfx_tests = True
            if p in host_gfx_deps:
                host_tests = True
            if p in tex_deps:
                tex_tests = True
        else:
            host_tests = gfx_tests = tex_tests = True

    return CScope(
        host_tests=host_tests,
        gfx_tests=gfx_tests,
        tex_tests=tex_tests,
        skip_third_party_ios=skip_tp,
    )


PY_IMPORT_RE = re.compile(r'(?:^|\n|;)\s*(?:import\s+([A-Za-z0-9_,\s]+)|from\s+([A-Za-z0-9_.]+)\s+import)')


def _strip_comment_lines(text: str, path: str) -> str:
    """Drop comment-only lines (and Makefile inline comments) so doc comments do not look like callers."""
    if Path(path).name == 'Makefile':
        return '\n'.join(line.split('#', 1)[0] for line in text.splitlines())
    return '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('#'))


def _read_prod_texts(repo: Path = REPO) -> dict[str, str]:
    texts: dict[str, str] = {}
    for pat in PROD_GLOBS:
        for p in sorted(repo.glob(pat)):
            if not p.is_file():
                continue
            rel = p.relative_to(repo).as_posix()
            try:
                texts[rel] = _strip_comment_lines(p.read_text(errors='ignore'), rel)
            except OSError:
                continue
    return texts


def leaf_tool_tests(
    path: str,
    *,
    prod_texts: dict[str, str],
    test_texts: dict[str, str],
) -> list[str] | None:
    """Trace transitive non-gfx/non-core production callers of a script/tool and return matching tests (else None)."""
    visited: set[str] = {path}
    stack = [path]
    check_ci_refs = False
    while stack:
        cur = stack.pop()
        p = Path(cur)
        stem, name = p.stem, p.name
        name_re = re.compile(rf'(?<![A-Za-z0-9_]){re.escape(name)}\b')
        for pf, pt in prod_texts.items():
            if pf in visited:
                continue
            if stem not in _imported_stems(pt) and not name_re.search(pt):
                continue
            if pf == 'scripts/check_ci.py':
                check_ci_refs = True
                continue
            if pf.startswith(('dm/gfx/', 'dm/games/')) or Path(pf).name == 'Makefile':
                return None
            visited.add(pf)
            stack.append(pf)

    v_stems = {Path(v).stem for v in visited}
    v_name_res = [re.compile(rf'(?<![A-Za-z0-9_]){re.escape(Path(v).name)}\b') for v in visited]
    hits: set[str] = set()
    for tf, tt in test_texts.items():
        if tf == 'dm/tools/tests/test_check_ci.py' and not check_ci_refs and path != 'scripts/check_ci.py':
            continue
        if (_imported_stems(tt) & v_stems) or any(r.search(tt) for r in v_name_res):
            hits.add(tf)
    return sorted(hits)


def _all_test_files(dirs: tuple[str, ...], repo: Path = REPO) -> list[str]:
    out: list[str] = []
    for rel in dirs:
        d = repo / rel
        if d.is_dir():
            out.extend(str(p.relative_to(repo).as_posix()) for p in sorted(d.glob('test_*.py')))
    return out


def _read_test_texts(dirs: tuple[str, ...], repo: Path = REPO) -> dict[str, str]:
    texts: dict[str, str] = {}
    for rel in _all_test_files(dirs, repo):
        try:
            texts[rel] = (repo / rel).read_text(errors='ignore')
        except OSError:
            continue
    return texts


def _imported_stems(text: str) -> set[str]:
    stems: set[str] = set()
    for m in PY_IMPORT_RE.finditer(text):
        if m.group(1):
            for part in m.group(1).split(','):
                tok = part.strip().split()
                if tok:
                    stems.add(tok[0].split('.')[0])
        elif m.group(2):
            stems.add(m.group(2).split('.')[0])
    return stems


def find_tests_mentioning(
    tokens: list[str],
    dirs: tuple[str, ...],
    *,
    case_insensitive: bool = False,
    texts: dict[str, str] | None = None,
    repo: Path = REPO,
) -> list[str]:
    if not tokens:
        return []
    corpus = texts if texts is not None else _read_test_texts(dirs, repo)
    needles = [t.lower() for t in tokens] if case_insensitive else list(tokens)
    hits: list[str] = []
    for rel, txt in corpus.items():
        if rel == 'dm/tools/tests/test_check_ci.py':
            continue
        if not any(rel.startswith(d + '/') for d in dirs):
            continue
        hay = txt.lower() if case_insensitive else txt
        if any(n in hay for n in needles):
            hits.append(rel)
    return sorted(hits)


def reverse_test_importers(test_paths: list[str], *, texts: dict[str, str] | None = None, repo: Path = REPO) -> list[str]:
    """Return test_paths plus all test_*.py files that transitively import them."""
    corpus = texts if texts is not None else _read_test_texts(PY_TEST_DIRS, repo)
    by_stem: dict[str, list[str]] = {}
    for rel in corpus:
        by_stem.setdefault(Path(rel).stem, []).append(rel)
    for rel in test_paths:
        stems = by_stem.setdefault(Path(rel).stem, [])
        if rel not in stems:
            stems.append(rel)
    rev: dict[str, set[str]] = {}
    for rel, txt in corpus.items():
        for stem in _imported_stems(txt):
            for target in by_stem.get(stem, ()):
                if target != rel:
                    rev.setdefault(target, set()).add(rel)
    seen = set(test_paths)
    stack = list(test_paths)
    while stack:
        cur = stack.pop()
        for nxt in rev.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return sorted(seen)


def gfx_reachable_tool_stems(repo: Path = REPO) -> set[str]:
    """Return dm/tools/*.py module stems imported directly or transitively by dm/gfx/{tools,tests}."""
    tools_dir = repo / 'dm/tools'
    if not tools_dir.is_dir():
        return set()
    tool_stems = {p.stem for p in tools_dir.glob('*.py')}
    used: set[str] = set()
    for rel in ('dm/gfx/tools', 'dm/gfx/tests'):
        d = repo / rel
        if not d.is_dir():
            continue
        for p in d.glob('*.py'):
            try:
                used |= _imported_stems(p.read_text(errors='ignore')) & tool_stems
            except OSError:
                continue
    # Transitive closure within dm/tools/*.py.
    stack = list(used)
    while stack:
        stem = stack.pop()
        p = tools_dir / f'{stem}.py'
        if not p.is_file():
            continue
        try:
            more = (_imported_stems(p.read_text(errors='ignore')) & tool_stems) - used
        except OSError:
            continue
        used |= more
        stack.extend(more)
    return used


def test_file_needs_metal_warm(path: str, *, texts: dict[str, str] | None = None, repo: Path = REPO) -> bool:
    if path in METAL_WARM_EXEMPT:
        return False
    if path.startswith('dm/gfx/tests/'):
        return True
    txt = texts.get(path) if texts is not None else None
    if txt is None:
        try:
            txt = (repo / path).read_text(errors='ignore')
        except OSError:
            return True
    if _imported_stems(txt) & METAL_WARM_IMPORTS:
        return True
    return bool(METAL_WARM_RE.search(txt))


def is_tool_tests_path(path: str) -> bool:
    if is_prewarm_manifest(path) or Path(path).name in NON_CODE_NAMES:
        return False
    if path.endswith('.py'):
        return True
    if path in ('pyproject.toml', 'README.md', 'AGENTS.md', '.clang-tidy'):
        return True
    if path.startswith(('dm/games/', 'dm/tools/', 'dm/gfx/', 'dm/host/', 'dm/ios/', 'dm/mac/', 'scripts/', '.github/')):
        return True
    return False


def select_tool_tests(changed: list[str], *, full: bool = False, repo: Path = REPO) -> ToolTestPlan:
    """Narrow local tool-tests to the changed files when sound; fall back to full suite otherwise."""
    if not changed:
        return ToolTestPlan()

    selected: set[str] = set()
    profile_headers: set[str] = set()
    changed_tests: list[str] = []
    needs_full = False
    needs_non_gfx_all = False
    texts: dict[str, str] | None = None
    prod_texts: dict[str, str] | None = None
    gfx_tools: set[str] | None = None

    def get_texts() -> dict[str, str]:
        nonlocal texts
        if texts is None:
            texts = _read_test_texts(PY_TEST_DIRS, repo)
        return texts

    def get_prod_texts() -> dict[str, str]:
        nonlocal prod_texts
        if prod_texts is None:
            prod_texts = _read_prod_texts(repo)
        return prod_texts

    for p in changed:
        if is_prewarm_manifest(p) or Path(p).name in NON_CODE_NAMES or p.startswith('gui/') or p == '.github/workflows/gui-release.yml':
            continue

        if full:
            if is_tool_tests_path(p) or is_docs_path(p):
                needs_full = True
            continue

        if p in WORKFLOW_TESTS:
            selected.update(WORKFLOW_TESTS[p])
            continue

        if p == 'README.md':
            selected.update((
                'dm/tools/tests/test_ci_toolchain.py',
                'dm/tools/tests/test_docs.py',
                'dm/tools/tests/test_env_switches.py',
            ))
            continue

        if p in ('AGENTS.md', 'dm/games/README.md') or p.startswith('docs/') or p.endswith('.md'):
            selected.add('dm/tools/tests/test_docs.py')
            continue

        gm = GAME_FILE_RE.fullmatch(p)
        if gm:
            gid, rel_name = gm.group(1), gm.group(2)
            if rel_name == 'game.tsv':
                if (repo / p).is_file():
                    profile_headers.add(gid)
                selected.update((
                    'dm/tools/tests/test_architecture.py',
                    'dm/tools/tests/test_docs.py',
                    'dm/tools/tests/test_game_profile.py',
                    'dm/tools/tests/test_patches.py',
                ))
                selected.update(find_tests_mentioning([gid], NON_GFX_TEST_DIRS, case_insensitive=True, texts=get_texts(), repo=repo))
                continue
            if rel_name == 'patches.py':
                selected.update((
                    'dm/tools/tests/test_docs.py',
                    'dm/tools/tests/test_patches.py',
                    'dm/tools/tests/test_profile_patches.py',
                    'dm/tools/tests/test_shared_game_patches.py',
                ))
                selected.update(find_tests_mentioning([gid], NON_GFX_TEST_DIRS, case_insensitive=True, texts=get_texts(), repo=repo))
                continue
            if rel_name in ('smoke.tsv', 'validated.tsv'):
                selected.add('dm/tools/tests/test_regress.py')
                continue
            if rel_name == 'bench.tsv':
                selected.add('dm/tools/tests/test_bench.py')
                continue
            if rel_name == 'usage.tsv':
                selected.add('dm/tools/tests/test_usage.py')
                continue
            if '/' not in rel_name and rel_name.endswith('.tsv'):
                selected.update(('dm/tools/tests/test_docs.py', 'dm/tools/tests/test_game_profile.py'))
                continue
            needs_full = True
            break

        if TEST_FILE_RE.fullmatch(p):
            changed_tests.append(p)
            selected.add('dm/tools/tests/test_run_tool_tests.py')
            continue

        if TEST_HELPER_RE.fullmatch(p):
            consumers = [t for t in reverse_test_importers([p], texts=get_texts(), repo=repo) if t != p]
            if consumers:
                changed_tests.extend(consumers)
                selected.add('dm/tools/tests/test_run_tool_tests.py')
                continue

        if is_c_host_or_gfx_path(p):
            selected.update(C_INVARIANT_TESTS)
            name = Path(p).name
            if p.startswith('dm/gfx/nvn/'):
                selected.update(('dm/tools/tests/test_dmsh_abi.py', 'dm/tools/tests/test_residency_naming.py'))
                if p.endswith('.h') or name in ('hle_nvn.c', 'nvn_capture.c'):
                    selected.update(('dm/gfx/tests/test_nvn_rt_api.py', 'dm/gfx/tests/test_nvn_rt_program.py'))
                if name == 'nvn_ndve.inc':
                    selected.add('dm/gfx/tests/test_ndve_engine.py')
                if name in ('nvn_shader.m', 'nvn_pso.m'):
                    selected.add('dm/gfx/tests/test_dmsh_metalwa.py')
            elif p.startswith('dm/gfx/gl/'):
                selected.add('dm/tools/tests/test_gl_aliases.py')
            elif p.startswith('dm/gfx/msl/') or p == 'dm/host/Makefile':
                selected.add('dm/tools/tests/test_host_msl.py')
                if name == 'ndve_engine.metal':
                    selected.add('dm/gfx/tests/test_ndve_engine.py')
            elif p.startswith('dm/gfx/tests/'):
                selected.update(('dm/tools/tests/test_gfx_tests_makefile.py', 'dm/tools/tests/test_host_msl.py'))
                if p.startswith('dm/gfx/tests/rt_api/'):
                    selected.update(('dm/gfx/tests/test_nvn_rt_api.py', 'dm/gfx/tests/test_nvn_rt_program.py'))
            tokens = [p] if name in ('Makefile', '.gitignore') else [p, name]
            if p.startswith('dm/gfx/nvn/') and p.endswith('.inc'):
                tokens.extend(('dm/gfx/nvn/nvn_mtl.m', 'nvn_mtl.m'))
            selected.update(find_tests_mentioning(tokens, NON_GFX_TEST_DIRS, texts=get_texts(), repo=repo))
            continue

        if p.startswith('dm/ios/') and p != 'dm/ios/tools/ios_metal.py':
            selected.update(_all_test_files(('dm/ios/tests',), repo))
            selected.update(('dm/tools/tests/test_architecture.py', 'dm/tools/tests/test_docs.py', 'dm/tools/tests/test_env_switches.py'))
            selected.update(find_tests_mentioning([p, Path(p).name], ('dm/tools/tests',), texts=get_texts(), repo=repo))
            continue

        # Python tools/scripts outside dm/gfx's import graph cannot affect the 111 dm/gfx/tests shader suites.
        # Provably leaf scripts/tools (zero production callers) narrow further to the tests that reference them.
        if p.startswith('scripts/') and p.count('/') == 1 and p.endswith('.py'):
            leaf_hits = leaf_tool_tests(p, prod_texts=get_prod_texts(), test_texts=get_texts())
            if leaf_hits is not None:
                selected.add('dm/tools/tests/test_env_switches.py')
                selected.update(leaf_hits)
                changed_tests.extend(leaf_hits)
            else:
                needs_non_gfx_all = True
            continue
        if p.startswith('scripts/') or (p.startswith('dm/mac/') and p != 'dm/mac/min_os.mk'):
            needs_non_gfx_all = True
            continue
        if p.startswith('dm/tools/patches/') and p.endswith('.py'):
            needs_non_gfx_all = True
            continue
        if p.startswith('dm/tools/') and p.count('/') == 2 and p.endswith('.py'):
            if gfx_tools is None:
                gfx_tools = gfx_reachable_tool_stems(repo)
            if Path(p).stem not in gfx_tools:
                leaf_hits = leaf_tool_tests(p, prod_texts=get_prod_texts(), test_texts=get_texts())
                if leaf_hits is not None:
                    selected.add('dm/tools/tests/test_env_switches.py')
                    selected.update(leaf_hits)
                    changed_tests.extend(leaf_hits)
                else:
                    needs_non_gfx_all = True
                continue

        if is_tool_tests_path(p):
            needs_full = True
            break

    if needs_full:
        return ToolTestPlan(mode='full', include_kpka=True, warm_metal=True)

    if needs_non_gfx_all:
        selected.update(_all_test_files(NON_GFX_TEST_DIRS, repo))

    if changed_tests:
        selected.update(reverse_test_importers(changed_tests, texts=get_texts(), repo=repo))

    existing = sorted(f for f in selected if (repo / f).is_file())
    if not existing and not profile_headers:
        return ToolTestPlan()

    include_kpka = 'dm/gfx/tests/test_kpka.py' in existing
    warm_metal = any(test_file_needs_metal_warm(f, texts=texts, repo=repo) for f in existing)
    return ToolTestPlan(
        mode='focused',
        files=existing,
        profile_headers=sorted(profile_headers),
        include_kpka=include_kpka,
        warm_metal=warm_metal,
    )


def select_jobs(
    changed: list[str],
    *,
    fast: bool = False,
    full: bool = False,
    profiles: tuple[str, ...] = DEFAULT_BUILD_PROFILES,
    tool_plan: ToolTestPlan | None = None,
    repo: Path = REPO,
) -> list[str]:
    """Choose the CI jobs that a list of repo-relative changed paths can affect."""
    plan = tool_plan if tool_plan is not None else select_tool_tests(changed, full=full, repo=repo)
    want: set[str] = set()
    for p in changed:
        if match_any(p, LINT_PY_PATTERNS):
            want.add('lint-python')
        if is_lint_c_path(p):
            want.add('lint-c')
        if is_host_or_gfx_code(p):
            want.add('host-tests')
            if not fast:
                want.add('sanitizers')
        if is_build_path(p, profiles) and not fast:
            want.add('build')
        if not fast and is_ios_build_path(p, full=full):
            want.add('ios-build')
        if p.startswith('gui/') or p == '.github/workflows/gui-release.yml':
            want.add('gui')

    if plan.mode == 'full':
        want.add('tool-tests')
    elif plan.mode == 'focused':
        if plan.files == ['dm/tools/tests/test_docs.py'] and not plan.profile_headers:
            want.add('docs')
        else:
            want.add('tool-tests')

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


def parse_covered_gfx_targets(text: str) -> set[str]:
    """Read the gfx test targets already compiled/run by host-tests/sanitizers from tests.yml."""
    m_cov = re.search(r'^\s+covered="([^"]+)"', text, re.M)
    return set(m_cov.group(1).split()) if m_cov else set()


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


def run_parallel_bins(bins: list[str], *, cwd: Path, parallel: int) -> int:
    """Run compiled CPU test binaries in parallel without interleaving output (t_dirty_reuse first)."""
    if not bins:
        return 0
    order = sorted(bins, key=lambda t: (0 if t == 't_dirty_reuse' else 1, t))
    workers = max(1, min(parallel, len(order)))

    def run_one(name: str) -> tuple[str, int, float, str]:
        t0 = time.monotonic()
        r = subprocess.run([f'./{name}'], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        return name, r.returncode, time.monotonic() - t0, r.stdout

    t_all = time.monotonic()
    failed: list[str] = []
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for fut in cf.as_completed([ex.submit(run_one, name) for name in order]):
            name, rc, dt, out = fut.result()
            print(f'=== {name} ({dt:.1f}s) ===', flush=True)
            if out:
                print(out, end='' if out.endswith('\n') else '\n', flush=True)
            if rc != 0:
                print(f'[RED] {name} failed (exit {rc})', file=sys.stderr, flush=True)
                failed.append(name)
    print(f'Ran {len(order)} binaries in {time.monotonic() - t_all:.1f}s ({workers} workers): {len(failed)} failed', flush=True)
    return 1 if failed else 0


def default_lint_c_cache_dir(repo: Path = REPO) -> str:
    """Share clang-tidy cache across git worktrees via git-common-dir (fallback: dm/host/gen/lint-c-cache)."""
    r = git_run('rev-parse', '--git-common-dir', repo=repo)
    if r.returncode == 0 and r.stdout.strip():
        common = Path(r.stdout.strip())
        if not common.is_absolute():
            common = (repo / common).resolve()
        return str(common / 'nxnative-lint-c-cache')
    return 'dm/host/gen/lint-c-cache'


def ccache_env(repo: Path = REPO) -> dict[str, str | None]:
    """Allow ccache hits on -g builds across git worktrees and the main checkout."""
    return {'CCACHE_NOHASHDIR': '1', 'CCACHE_BASEDIR': str(repo.resolve())}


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
    tool_plan: ToolTestPlan | None = None,
    c_scope: CScope | None = None,
    covered_gfx_targets: set[str] | None = None,
    selected_jobs: set[str] | None = None,
    partial_c_files: list[str] | None = None,
    lint_c_cache_dir: str | None = None,
    header_dir: Path | None = None,
    ios_smoke_dir: Path | None = None,
    use_ccache: bool | None = None,
    repo: Path = REPO,
) -> list[Step]:
    j = f'-j{parallel}'
    ccache_on = bool(shutil.which('ccache')) if use_ccache is None else use_ccache
    ccache_args = ['CCACHE=ccache'] if ccache_on else []
    cc_env: dict[str, str | None] | None = ccache_env(repo) if ccache_on else None
    scope = c_scope if c_scope is not None else CScope()
    jobs_set = selected_jobs or set()

    if job == 'docs':
        return [Step('Docs and link checks', [tool_python, '-m', 'unittest', 'dm/tools/tests/test_docs.py'])]

    if job == 'lint-python':
        py = lint_python or '<lint-venv>/bin/python3'
        cmd = [py, 'dm/tools/lint_python.py']
        if base:
            cmd += ['--against', base]
        return [Step('ruff and pyright ratchet', cmd)]

    if job == 'tool-tests':
        plan = tool_plan if tool_plan is not None else ToolTestPlan(mode='full', include_kpka=True, warm_metal=True)
        xlate = str(REPO / 'dm/gfx/tools/dmsh_xlate_bin/dmsh_xlate')
        tool_env: dict[str, str | None] = {
            'DM_GAME': game,
            'DMSH_TEST_XLATE': xlate,
            'DOTNET_ROLL_FORWARD': os.environ.get('DOTNET_ROLL_FORWARD', 'Major'),
        }
        steps: list[Step] = []
        for gid in plan.profile_headers:
            out_h = str(header_dir / f'{gid}_game.h') if header_dir else f'<tmp>/{gid}_game.h'
            steps.append(Step(f'Validate game.tsv header ({gid})', [tool_python, 'dm/games/game.py', 'header', gid, out_h]))
        if plan.warm_metal and sys.platform == 'darwin' and shutil.which('xcrun'):
            # Clear any poisoned $TMPDIR/xcrun_db (e.g. a prior sandboxed xcrun call that hit EPERM on
            # cryptexd's MetalToolchain mount) and mount MetalToolchain once before parallel workers run.
            steps.append(Step('Warm Metal toolchain', ['xcrun', '--kill-cache', '-sdk', 'macosx', 'metal', '--version']))
        if plan.include_kpka:
            steps.append(Step('test_kpka (without DM_GAME)', [tool_python, 'dm/gfx/tests/test_kpka.py'], env={'DM_GAME': None}))
        if plan.mode == 'focused':
            if plan.files:
                steps.append(Step(
                    f'Focused Python tests ({len(plan.files)} file{"s" if len(plan.files) != 1 else ""})',
                    [tool_python, 'dm/tools/run_tool_tests.py', '-j', str(parallel), *plan.files],
                    env=tool_env,
                ))
        else:
            steps.append(Step('Python tool, iOS, and gfx tests', [tool_python, 'dm/tools/run_tool_tests.py', '-j', str(parallel)], env=tool_env))
        return steps

    if job == 'gui':
        return [
            Step('Swift GUI unit tests', ['swift', 'test', '--package-path', 'gui']),
            Step('GUI privacy strings and bundle check', [tool_python, '-m', 'unittest', 'dm/tools/tests/test_gui_app.py']),
            Step('GUI app bundle build (/bin/bash 3.2)', ['/bin/bash', './gui/build_app.sh'], env={'MAKE_DMG': '0'}),
        ]

    if job == 'lint-c':
        cache_dir = lint_c_cache_dir if lint_c_cache_dir is not None else default_lint_c_cache_dir(repo)
        tidy_cmd = [sys.executable, 'dm/tools/lint_c.py', 'tidy', '--cache-dir', cache_dir, '-j', str(parallel)]
        if base and not partial_c_files:
            tidy_cmd += ['--against', base]
        if partial_c_files:
            tidy_cmd += partial_c_files
        label = f'clang-tidy (fast: {len(partial_c_files)} changed sources)' if partial_c_files else 'clang-tidy ratchet (cached)'
        return [
            Step('Compile database (compdb)', [sys.executable, 'dm/tools/lint_c.py', 'compdb', '--game', game]),
            Step(label, tidy_cmd),
        ]

    if job == 'host-tests':
        gfx_dir = REPO / 'dm/gfx/tests'
        steps = []
        if scope.host_tests:
            steps.extend([
                Step('Host unit tests', ['make', '-C', 'dm/host/tests', f'GAME={game}', j, *ccache_args, 'run'], env=cc_env),
                Step('Host TSan (audio, HID, memory)', ['make', '-C', 'dm/host/tests', f'GAME={game}', j, *ccache_args, 'tsan', 'memory-tsan'], env=cc_env),
            ])
        if scope.tex_tests:
            steps.extend([
                Step('Build CPU texture tests', ['make', '-C', 'dm/gfx/tex/tests', 't_tex']),
                Step('Run CPU texture tests', ['./dm/gfx/tex/tests/t_tex']),
            ])
        if scope.gfx_tests:
            gfx_build_targets = list(dict.fromkeys([
                't_thermal', 't_thermal_tsan',
                't_perf_order', 't_perf_order_tsan',
                't_gpuarchiver',
                't_dirty_init_tsan', 't_dirty_reuse_tsan',
                't_present_history_tsan',
                't_gl_imports',
                *cpu_gfx,
            ]))
            gfx_run_bins = list(dict.fromkeys([*cpu_gfx, 't_gpuarchiver', 't_present_history_tsan']))
            tsan_no_abort: dict[str, str | None] = {'TSAN_OPTIONS': 'halt_on_error=1:abort_on_error=0'}
            steps.extend([
                Step(
                    f'Build {len(gfx_build_targets)} CPU-only and TSan gfx tests',
                    ['make', f'GAME={game}', j, *ccache_args, *gfx_build_targets],
                    cwd=gfx_dir,
                    env=cc_env,
                ),
                Step(
                    f'Run {len(gfx_run_bins)} CPU-only gfx tests (parallel)',
                    [sys.executable, 'scripts/check_ci.py', '-j', str(parallel), '--bin-dir', 'dm/gfx/tests', '--run-bins', *gfx_run_bins],
                ),
                Step('Thermal cap', ['./t_thermal'], cwd=gfx_dir),
                Step('Thermal cap (disabled)', ['./t_thermal'], cwd=gfx_dir, env={'DM_THERMAL_CAP': '0'}),
                Step('Thermal cap TSan', ['./t_thermal_tsan'], cwd=gfx_dir),
                Step('Thermal cap TSan (disabled)', ['./t_thermal_tsan'], cwd=gfx_dir, env={'DM_THERMAL_CAP': '0'}),
                Step('Run t_perf_order --cpu', ['./t_perf_order', '--cpu'], cwd=gfx_dir),
                Step('Run t_perf_order_tsan --cpu', ['./t_perf_order_tsan', '--cpu'], cwd=gfx_dir),
                Step('dirty-init TSan', ['./t_dirty_init_tsan'], cwd=gfx_dir, env=tsan_no_abort),
                Step('dirty-reuse TSan', ['./t_dirty_reuse_tsan', '2000'], cwd=gfx_dir, env=tsan_no_abort),
                Step('OpenGL imports CPU check', ['./t_gl_imports', '--cpu'], cwd=gfx_dir, env={'MTL_DEBUG_LAYER': '1'}),
                Step('OpenGL imports CPU stubs check', ['./t_gl_imports', '--cpu', '--stubs'], cwd=gfx_dir, env={'MTL_DEBUG_LAYER': '1'}),
            ])
        return steps

    if job == 'sanitizers':
        steps = []
        if scope.gfx_tests:
            steps.extend([
                Step('Registration sections (ASan/UBSan)', ['make', '-C', 'dm/gfx/tests', f'GAME={game}', j, *ccache_args, 'registration-asan'], env=cc_env),
                Step('Yaz0 decoder (ASan/UBSan)', ['make', '-C', 'dm/gfx/tests', *ccache_args, 'yaz0-asan'], env=cc_env),
            ])
        if scope.host_tests:
            steps.append(Step('Host unit tests (ASan/UBSan)', ['make', '-C', 'dm/host/tests', f'GAME={game}', j, *ccache_args, 'asan'], env=cc_env))
        if scope.tex_tests:
            steps.append(Step('CPU texture tests (ASan/UBSan)', ['make', '-C', 'dm/gfx/tex/tests', 'asan']))
        if scope.host_tests:
            steps.append(Step('Host threaded tests (TSan)', ['make', '-C', 'dm/host/tests', f'GAME={game}', j, *ccache_args, 'tsan-threads'], env=cc_env))
        return steps

    if job == 'build':
        steps = [Step('Metal compiler check', [sys.executable, 'dm/gfx/tools/own_compilers.py', '--check-metal'])]
        for g in profiles:
            steps.append(Step(f'Build Mac dmhost ({g})', ['make', '-C', 'dm/host', f'GAME={g}', j, *ccache_args, 'dmhost'], env=cc_env))
        if scope.gfx_tests:
            if covered_gfx_targets and {'host-tests', 'sanitizers'} <= jobs_set:
                gfx_targets = [t for t in all_gfx_targets if t not in covered_gfx_targets]
                gfx_label = f'Compile {len(gfx_targets)} remaining gfx tests (-O0, no -g)'
            else:
                gfx_targets = list(all_gfx_targets)
                gfx_label = f'Compile all {len(gfx_targets)} gfx tests (-O0, no -g)'
            if gfx_targets:
                steps.append(Step(gfx_label, ['make', '-C', 'dm/gfx/tests', f'GAME={game}', j, *ccache_args, 'DEBUG=', 'OPT=-O0', *gfx_targets], env=cc_env))
        if 'ios-build' not in jobs_set:
            ios_cmd = [sys.executable, 'dm/ios/tools/compile_check.py']
            if scope.skip_third_party_ios:
                ios_cmd.append('--skip-third-party')
            steps.append(Step('iOS host sources compile check', ios_cmd, env={'GAME': game}))
        return steps

    if job == 'ios-build':
        out_dir = str(ios_smoke_dir) if ios_smoke_dir else '<tmp>/ios-smoke'
        return [Step('Unsigned iOS smoke build', [sys.executable, 'dm/ios/tools/build_smoke.py', '--output', out_dir, '-j', str(parallel)], env={'GAME': game})]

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
    ap.add_argument('--full', action='store_true', help='Run full un-narrowed tool-tests and also run ios-build when dm/host or dm/gfx changed')
    ap.add_argument('-j', '--parallel', type=int, default=os.cpu_count() or 4, help='Parallelism for make, clang-tidy, and tool tests')
    ap.add_argument('--game', default=os.environ.get('GAME'), help=f'Game profile ID for host/gfx tests (default: {DEFAULT_GAME})')
    ap.add_argument('--lint-python', help='Python binary with .github/requirements/lint.txt installed (default: LINT_PYTHON or auto-detect)')
    ap.add_argument('-k', '--keep-going', action='store_true', help='Run all selected jobs even after a failure')
    ap.add_argument('-n', '--dry-run', action='store_true', help='Print selected jobs and commands without running them')
    ap.add_argument('--install-hook', action='store_true', help='Install a git pre-push hook that runs this script')
    ap.add_argument('--force', action='store_true', help='With --install-hook, overwrite an existing non-nxnative pre-push hook')
    ap.add_argument('--run-bins', nargs='+', help=argparse.SUPPRESS)
    ap.add_argument('--bin-dir', default='dm/gfx/tests', help=argparse.SUPPRESS)
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.run_bins:
        bin_dir = Path(args.bin_dir)
        if not bin_dir.is_absolute():
            bin_dir = (REPO / bin_dir).resolve()
        return run_parallel_bins(args.run_bins, cwd=bin_dir, parallel=args.parallel)
    if args.install_hook:
        return install_pre_push_hook(force=args.force)

    tests_yml_text = TESTS_YML.read_text()
    yml_game, profiles, cpu_gfx = parse_tests_yml(tests_yml_text)
    covered_gfx_targets = parse_covered_gfx_targets(tests_yml_text)
    game = args.game or yml_game
    all_gfx_targets = parse_gfx_test_targets(GFX_TESTS_MK.read_text())
    base = resolve_base(args.base)

    changed: list[str] = []
    tool_plan: ToolTestPlan | None = None
    c_scope: CScope | None = None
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
        tool_plan = select_tool_tests(changed, full=args.full)
        c_scope = select_c_scope(changed, full=args.full)
        jobs = select_jobs(changed, fast=args.fast, full=args.full, profiles=profiles, tool_plan=tool_plan)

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
    if tool_plan and tool_plan.mode == 'focused' and 'tool-tests' in jobs:
        hdr_note = f', {len(tool_plan.profile_headers)} profile header(s)' if tool_plan.profile_headers else ''
        print(f'check_ci: focused tool-tests ({len(tool_plan.files)} test file(s){hdr_note}; pass --full for the complete suite)')
    if c_scope and any(j in jobs for j in ('host-tests', 'sanitizers', 'build')) and not (
        c_scope.host_tests and c_scope.gfx_tests and c_scope.tex_tests and not c_scope.skip_third_party_ios
    ):
        parts = [
            f'host={"on" if c_scope.host_tests else "off"}',
            f'gfx={"on" if c_scope.gfx_tests else "off"}',
            f'tex={"on" if c_scope.tex_tests else "off"}',
        ]
        if c_scope.skip_third_party_ios:
            parts.append('ios-compile=no-3p')
        print(f'check_ci: narrowed C scope ({", ".join(parts)}; pass --full for all)')
    if lint_python and ('lint-python' in jobs or 'tool-tests' in jobs):
        print(f'check_ci: lint/tool python: {lint_python}')
    if partial_c:
        print('check_ci: --fast partial clang-tidy (does not detect shrunk baseline entries; run without --fast before push)')

    t_all = time.monotonic()
    results: list[tuple[str, bool, float]] = []
    jobs_set = set(jobs)
    with tempfile.TemporaryDirectory(prefix='nxnative-check-ci-') as tmp:
        ios_dir = Path(tmp) / 'ios-smoke'
        hdr_dir = Path(tmp) / 'profile-headers'
        hdr_dir.mkdir()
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
                tool_plan=tool_plan if job == 'tool-tests' else None,
                c_scope=c_scope if job in ('host-tests', 'sanitizers', 'build') else None,
                covered_gfx_targets=covered_gfx_targets if job == 'build' else None,
                selected_jobs=jobs_set,
                partial_c_files=partial_c if job == 'lint-c' else None,
                header_dir=None if args.dry_run else (hdr_dir if job == 'tool-tests' else None),
                ios_smoke_dir=None if args.dry_run else (ios_dir if job == 'ios-build' else None),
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
