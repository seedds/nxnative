#!/usr/bin/env python3
"""Run Python unittest files in parallel without interleaving their output.

Used by the Tool tests CI job (.github/workflows/tests.yml) and usable locally:
each test file runs in its own Python subprocess, largest files first so slow
suites do not trail at the end, with optional per-file logs and GitHub Actions
group/error annotations."""
import argparse
import collections
import concurrent.futures as cf
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import TextIO

REPO = Path(__file__).resolve().parents[2]
DEFAULT_DIRS = ('dm/tools/tests', 'dm/ios/tests', 'dm/gfx/tests')


def default_files(repo: Path = REPO) -> list[str]:
    out: list[str] = []
    for rel in DEFAULT_DIRS:
        out.extend(str(p.relative_to(repo)) for p in sorted((repo / rel).glob('test_*.py')))
    return out


def log_filename(path: str, basename_counts: collections.Counter[str]) -> str:
    p = Path(path)
    if basename_counts[p.name] == 1:
        return f'{p.name}.log'
    safe = '_'.join(part for part in p.parts if part not in ('', os.sep, '.', '..'))
    return f'{safe}.log'


def run_file(path: str, python: str = sys.executable) -> tuple[str, int, float, str]:
    t0 = time.monotonic()
    p = Path(path)
    target = path
    cwd: Path | None = None
    if p.is_absolute():
        try: target = str(p.relative_to(Path.cwd()))
        except ValueError: target, cwd = p.name, p.parent
    # Disable persistent MSBuild worker nodes and build servers across parallel test workers:
    # reused .NET 11 / NuGet 8.0-rc worker nodes can carry a stale empty user-profile cache,
    # writing relative .nuget/ directories into project folders and failing with NETSDK1127.
    env = dict(os.environ)
    env.setdefault('MSBUILDDISABLENODEREUSE', '1')
    env.setdefault('DOTNET_CLI_DO_NOT_USE_MSBUILD_SERVER', '1')
    r = subprocess.run([python, '-m', 'unittest', '-v', target], cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return path, r.returncode, time.monotonic() - t0, r.stdout


def order_files(files: list[str]) -> list[str]:
    """Dispatch larger files first so heavy suites start early and finish before the tail."""
    def size_of(path: str) -> int:
        try: return os.path.getsize(path)
        except OSError: return 0
    return sorted(files, key=lambda p: (-size_of(p), p))


def run_all(files: list[str], *, jobs: int, logs: Path | None = None, gha: bool = False,
            stream: TextIO = sys.stdout, python: str = sys.executable) -> int:
    if not files:
        return 0
    workers = max(1, min(jobs, len(files)))
    if logs is not None:
        logs.mkdir(parents=True, exist_ok=True)
    counts = collections.Counter(Path(f).name for f in files)
    ordered = order_files(files)
    t0 = time.monotonic()
    total_cpu = 0.0
    failed: list[str] = []
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(run_file, f, python) for f in ordered]
        for fut in cf.as_completed(futs):
            path, rc, dt, out = fut.result()
            total_cpu += dt
            if logs is not None:
                (logs / log_filename(path, counts)).write_text(out)
            if gha:
                stream.write(f'::group::{path} ({dt:.1f}s)\n')
            else:
                stream.write(f'=== {path} ({dt:.1f}s) ===\n')
            stream.write(out)
            if out and not out.endswith('\n'):
                stream.write('\n')
            if rc != 0:
                failed.append(path)
                if gha:
                    stream.write(f'::error::{path} failed\n')
            if gha:
                stream.write('::endgroup::\n')
            stream.flush()
    wall = time.monotonic() - t0
    stream.write(f'Ran {len(files)} test files in {wall:.1f}s (sum {total_cpu:.1f}s, {workers} workers): {len(failed)} failed\n')
    if failed:
        stream.write('Failed: ' + ', '.join(sorted(failed)) + '\n')
    stream.flush()
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='Run Python unittest files in parallel.')
    ap.add_argument('files', nargs='*', help='Test files to run (default: dm/{tools,ios,gfx}/tests/test_*.py)')
    ap.add_argument('-j', '--jobs', type=int, default=os.cpu_count() or 1, help='Parallel workers (default: CPU count)')
    ap.add_argument('--logs', type=Path, help='Directory to write one .log file per test file')
    ap.add_argument('--gha', action='store_true', help='Emit GitHub Actions ::group:: and ::error:: annotations')
    args = ap.parse_args(argv)
    files = args.files or default_files()
    return run_all(files, jobs=args.jobs, logs=args.logs, gha=args.gha)


if __name__ == '__main__':
    sys.exit(main())
