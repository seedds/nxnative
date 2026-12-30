#!/usr/bin/env python3
"""Prepare a separate nxnative source worktree with local downstream commits."""

import argparse
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main",
                        help="locally available commit or ref (default: origin/main)")
    parser.add_argument("worktree", type=Path, help="new worktree path")
    parser.add_argument("patch", nargs="+", type=Path,
                        help="git format-patch files, in application order")
    args = parser.parse_args()

    repo = Path(__file__).resolve().parent.parent
    worktree = args.worktree.resolve()
    patches = [patch.resolve() for patch in args.patch]
    for patch in patches:
        if not patch.is_file():
            parser.error(f"patch is not a regular file: {patch}")
    if worktree.exists():
        parser.error(f"worktree path already exists: {worktree}")

    try:
        base = subprocess.check_output(
            ["git", "rev-parse", "--verify", "--end-of-options",
             f"{args.base}^{{commit}}"], cwd=repo, text=True,
        ).strip()
        subprocess.run(
            ["git", "worktree", "add", "--detach", str(worktree), base],
            cwd=repo, check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"Cannot prepare the upstream worktree: {exc}", file=sys.stderr)
        return 1

    try:
        subprocess.run(
            ["git", "am", "-3", "--", *map(str, patches)], cwd=worktree, check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        print(
            f"Patch application stopped in {worktree}. Inspect git status there "
            "and, if Git reports an in-progress am session, resolve with git am --continue "
            "or discard with git am --abort.",
            file=sys.stderr,
        )
        return 1

    print(f"Patched source is ready in {worktree}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
