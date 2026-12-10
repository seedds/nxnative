#!/usr/bin/env python3
"""Bundle the repository files needed by scripts/build_ipa_from_nsp.py into a
compressed tarball and SHA-256 stamp for NxNative.app/Contents/Resources/.

The archive is kept as a single resource file so ad-hoc codesign never mutates
committed native tool binaries (whose SHA-256s are checked against
dm/gfx/tools/dmsh_chain.lock), and the GUI extracts it into a writable
Application Support directory on first launch or after an app update.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tarfile

TOP_LEVEL_ENTRIES = ('LICENSE', 'scripts', 'dm')

EXCLUDED_DIRS = frozenset({
    'dm/host/tests',
    'dm/host/gen',
    'dm/gfx/tests',
    'dm/tools/tests',
    'dm/tools/fuzz',
    'dm/ios/tests',
    'dm/ios/Gen',
    'dm/ios/build',
    'dm/sanitizers',
})

COMMIT_STAMP_NAME = '.nxnative-commit'


def should_skip_dir(rel: str) -> bool:
    name = os.path.basename(rel)
    if name == '__pycache__' or name.endswith(('.xcodeproj', '.dSYM')):
        return True
    return rel in EXCLUDED_DIRS


def should_skip_file(rel: str) -> bool:
    name = os.path.basename(rel)
    if (
        name in ('.DS_Store', 'c1_full.tsv', 'cb_extent.tsv', 'pso_manifest.tsv.gz', 'pso_manifest.tsv')
        or name.startswith('._')
        or name.endswith('.pyc')
    ):
        return True
    if rel.startswith('dm/host/dmhost'):
        return True
    if rel.startswith('dm/games/') and name == 'README.md' and rel != 'dm/games/README.md':
        return True
    return False


def detect_commit(repo: Path) -> str | None:
    try:
        head = subprocess.run(
            ['git', '-C', str(repo), 'rev-parse', '--short=12', 'HEAD'],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        dirty = subprocess.run(
            ['git', '-C', str(repo), 'status', '--porcelain', '--untracked-files=no'],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        if head:
            return head + ('+dirty' if dirty else '')
    except (OSError, subprocess.CalledProcessError):
        pass
    stamp = repo / COMMIT_STAMP_NAME
    if stamp.is_file():
        value = stamp.read_text(encoding='utf-8').strip()
        return value or None
    return None


def iter_bundle_files(repo: Path):
    """Yield sorted (abs_path, arcname) pairs for every file included in the bundle."""
    repo = repo.resolve()
    for top in TOP_LEVEL_ENTRIES:
        path = repo / top
        if not path.exists():
            continue
        if path.is_file() or path.is_symlink():
            yield path, top
            continue
        for root, dirs, files in os.walk(path):
            rel_root = os.path.relpath(root, repo).replace(os.sep, '/')
            dirs[:] = sorted(d for d in dirs if not should_skip_dir(f'{rel_root}/{d}'))
            for fname in sorted(files):
                rel = f'{rel_root}/{fname}'
                if should_skip_file(rel):
                    continue
                yield Path(root) / fname, rel


def bundle_repo(repo: Path, archive_out: Path, stamp_out: Path) -> tuple[int, str]:
    """Write a gzip-compressed tar archive of the build-required repo files and its SHA-256 stamp."""
    repo = repo.resolve()
    archive_out.parent.mkdir(parents=True, exist_ok=True)
    stamp_out.parent.mkdir(parents=True, exist_ok=True)

    commit = detect_commit(repo)
    count = 0
    tmp_archive = archive_out.with_name(archive_out.name + '.tmp')
    try:
        with tarfile.open(tmp_archive, 'w:gz', compresslevel=6) as tf:
            for abs_path, arcname in iter_bundle_files(repo):
                tf.add(abs_path, arcname=arcname, recursive=False)
                count += 1
            if commit:
                payload = (commit + '\n').encode('utf-8')
                info = tarfile.TarInfo(name=COMMIT_STAMP_NAME)
                info.size = len(payload)
                info.mode = 0o644
                tf.addfile(info, io.BytesIO(payload))
                count += 1
        os.replace(tmp_archive, archive_out)
    finally:
        if tmp_archive.exists():
            tmp_archive.unlink()

    h = hashlib.sha256()
    with archive_out.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    digest = h.hexdigest()
    stamp_out.write_text(digest + '\n', encoding='utf-8')
    return count, digest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description='Bundle nxnative build files for NxNative.app')
    ap.add_argument('repo', type=Path, help='Repository root directory')
    ap.add_argument('archive', type=Path, help='Output .tar.gz path')
    ap.add_argument('stamp', type=Path, help='Output SHA-256 stamp path')
    args = ap.parse_args(argv)

    count, digest = bundle_repo(args.repo, args.archive, args.stamp)
    size_mb = args.archive.stat().st_size / (1024 * 1024)
    print(f'Bundled {count} repo files into {args.archive.name} ({size_mb:.1f} MB, sha256={digest[:12]})')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
