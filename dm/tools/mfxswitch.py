"""Resolve a static MFXSwitch framework for a personal Mac or iOS build."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from typing import Iterator, NamedTuple


def inside(root, path):
    resolved = path.resolve(strict=True)
    resolved.relative_to(root)
    return resolved


FRAMEWORK = 'MFXSwitchRuntime.framework'
PROVIDER_ID = re.compile(r'[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+')
INVALID_SDK = (OSError, ValueError, RuntimeError)
REGISTRY = Path('/Library/Application Support/MFXSwitch')


class SDK(NamedTuple):
    root: Path
    provider: str
    framework: Path
    entries: list[tuple[Path, Path | None]]


def inspect_sdk(entry, platform, key=None):
    root = entry.resolve(strict=True)
    manifest = json.loads(inside(root, root / 'manifest.json').read_text(encoding='utf-8'))
    if (not isinstance(manifest, dict) or type(manifest.get('schemaVersion')) is not int
            or manifest['schemaVersion'] != 2 or not isinstance(manifest.get('id'), str)
            or not PROVIDER_ID.fullmatch(manifest['id']) or (key and manifest['id'] != key)
            or not isinstance(manifest.get('name'), str) or not manifest['name']
            or not isinstance(manifest.get('overrides'), list)):
        raise ValueError('invalid MFXSwitch manifest')
    sdk = manifest.get('ios') if platform == 'iOS' else manifest
    if (not isinstance(sdk, dict) or not isinstance(sdk.get('overrides'), list)
            or 'temporal-upscaling' not in sdk['overrides']):
        raise ValueError(f'no {platform} temporal upscaling')
    if platform == 'iOS':
        if type(sdk.get('runtimeABI')) is not int or sdk['runtimeABI'] != 4:
            raise ValueError('incompatible iOS runtime ABI')
        minimum = sdk.get('minimumOSVersion')
        if (not isinstance(minimum, str) or not re.fullmatch(r'\d+(?:\.\d+){0,2}', minimum)
                or tuple(map(int, minimum.split('.'))) > (26, 0, 0)):
            raise ValueError('incompatible minimum iOS version')
    # Sibling provider variants can share the same app's SDK.
    boundary = next((p for p in root.parents if p.suffix == '.app'), root)
    framework = inside(boundary, root / platform / FRAMEWORK)
    required = ['MFXSwitchRuntime', 'Headers/MFXSwitchRuntime.h', 'Modules/module.modulemap']
    if platform == 'iOS':
        required += ['Info.plist', 'MFXSwitch.bundle/Info.plist']
    for name in required:
        f = inside(boundary, framework / name)
        if not f.is_file() or not f.stat().st_size:
            raise ValueError(f'missing SDK file {f}')
    entries = list(tree(boundary, framework)) if platform == 'iOS' else []
    return SDK(root, manifest['id'], framework, entries)


def tree(boundary: Path, folder: Path, parents: tuple[Path, ...] = ()) -> Iterator[tuple[Path, Path | None]]:
    """Resolve shared files inside the installation before staging any of them."""
    if folder in parents or not folder.is_dir():
        raise ValueError(f'invalid SDK directory {folder}')
    for entry in folder.iterdir():
        source = inside(boundary, entry)
        if source.is_dir():
            yield Path(entry.name), None
            for name, file in tree(boundary, source, parents + (folder,)):
                yield entry.name / name, file
        elif source.is_file():
            yield Path(entry.name), source
        else:
            raise ValueError(f'invalid SDK entry {entry}')


def select(platform, env, registry=REGISTRY):
    if env.get('DM_MFXSWITCH') != '1':
        return None
    path = env.get('DM_MFXSWITCH_PROVIDER')
    key = env.get('DM_MFXSWITCH_IOS_PROVIDER') if platform == 'iOS' else None
    providers = registry / 'providers'
    try:
        if path:
            return inspect_sdk(Path(path).expanduser(), platform)
        if key:
            if not PROVIDER_ID.fullmatch(key):
                raise ValueError('invalid provider ID')
            return inspect_sdk(providers / key, platform, key)
        link = os.readlink(registry / 'default')
        default = link.removeprefix('providers/')
        if default == link or not PROVIDER_ID.fullmatch(default):
            raise ValueError('invalid default registration')
        return inspect_sdk(providers / default, platform, default)
    except INVALID_SDK as error:
        print(f'MFXSwitch: {platform} SDK unavailable ({error})', file=sys.stderr)
    if not path and not key:
        try:
            for entry in sorted(providers.iterdir()):
                try:
                    return inspect_sdk(entry, platform, entry.name)
                except INVALID_SDK:
                    continue
        except OSError:
            pass
    print('MFXSwitch: using system MetalFX. Set DM_MFXSWITCH_PROVIDER to a compatible provider root.', file=sys.stderr)
    return None


def prepare(registry, gen):
    selected = select('iOS', os.environ, registry)
    if not selected:
        return
    dest = gen / 'sdk' / FRAMEWORK
    dest.mkdir(parents=True)
    for name, source in selected.entries:
        if source is None:
            (dest / name).mkdir()
        else:
            shutil.copyfile(source, dest / name)
    (dest.parent / 'provider_id.h').write_text(f'#define DM_PROVIDER_ID "{selected.provider}"\n')
    print('FRAMEWORK_SEARCH_PATHS = $(inherited) "$(SRCROOT)/Gen/sdk"')
    print('DM_MFX_CFLAGS = -DDM_MFX_IOS=1 -I"$(SRCROOT)/Gen/sdk"')
    print('DM_MFX_LIBS = -framework MFXSwitchRuntime -framework Foundation -lc++')
    print(f'MFXSwitch: linking {selected.provider}', file=sys.stderr)


if __name__ == '__main__':
    if sys.argv[1] == 'macOS':
        selected = select('macOS', dict(os.environ, DM_MFXSWITCH='1', DM_MFXSWITCH_PROVIDER=sys.argv[2]))
        if selected:
            print(shlex.quote(str(selected.framework.parent)))
    else:
        prepare(REGISTRY, Path('Gen'))
