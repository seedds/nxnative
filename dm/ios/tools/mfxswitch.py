"""Snapshot one registered MFXSwitch iOS SDK for IPA and Xcode builds."""
import json
import os
from pathlib import Path
import re
import shutil
import sys


def inside(root, path):
    resolved = path.resolve(strict=True)
    resolved.relative_to(root)
    return resolved


PROVIDER_ID = re.compile(r'[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+')
INVALID_SDK = (OSError, ValueError, RuntimeError)


def registration(registry, key):
    if not key:
        link = os.readlink(registry / 'default')
        if not link.startswith('providers/'):
            raise ValueError('invalid default registration')
        key = link[len('providers/'):]
    if not PROVIDER_ID.fullmatch(key):
        raise ValueError('invalid iOS provider ID')
    return registry / 'providers' / key


def inspect_sdk(entry):
    root = entry.resolve(strict=True)
    manifest = json.loads(inside(root, root / 'manifest.json').read_text(encoding='utf-8'))
    if (not isinstance(manifest, dict) or type(manifest.get('schemaVersion')) is not int
            or manifest['schemaVersion'] != 2 or manifest.get('id') != entry.name
            or not isinstance(manifest.get('name'), str) or not manifest['name']
            or not isinstance(manifest.get('overrides'), list)):
        raise ValueError('invalid MFXSwitch manifest')
    sdk = manifest.get('ios')
    if (not isinstance(sdk, dict) or type(sdk.get('runtimeABI')) is not int or sdk['runtimeABI'] != 4
            or not isinstance(sdk.get('overrides'), list) or 'temporal-upscaling' not in sdk['overrides']):
        raise ValueError('no compatible iOS runtime')
    minimum = sdk.get('minimumOSVersion')
    if (not isinstance(minimum, str) or not re.fullmatch(r'\d+(?:\.\d+){0,2}', minimum)
            or tuple(map(int, minimum.split('.'))) > (26, 0, 0)):
        raise ValueError('incompatible minimum iOS version')
    # Sibling provider variants can share the same app's SDK.
    boundary = next((p for p in root.parents if p.suffix == '.app'), root)
    sdk = inside(boundary, root / 'iOS')
    archive = inside(boundary, sdk / 'lib/libMFXSwitchRuntime.a')
    include = inside(boundary, sdk / 'include')
    resources = inside(boundary, sdk / 'Resources')
    for f in (archive, inside(boundary, include / 'MFXSwitchRuntime.h')):
        if not f.is_file() or not f.stat().st_size:
            raise ValueError('missing SDK file')
    return archive, list(tree(boundary, include)), list(tree(boundary, resources))


def tree(boundary, folder, parents=()):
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


def alternatives(registry):
    try:
        ids = sorted(p.name for p in (registry / 'providers').iterdir() if PROVIDER_ID.fullmatch(p.name))
    except OSError:
        return
    for key in ids:
        try:
            inspect_sdk(registration(registry, key))
        except INVALID_SDK:
            continue
        yield key


def prepare(registry, gen):
    if os.environ.get('DM_MFXSWITCH') != '1':
        return
    try:
        entry = registration(registry, os.environ.get('DM_MFXSWITCH_IOS_PROVIDER'))
        archive, headers, assets = inspect_sdk(entry)
    except INVALID_SDK as error:
        print(f'MFXSwitch: ignoring SDK ({error}), using system MetalFX', file=sys.stderr)
        for key in alternatives(registry):
            print(f'MFXSwitch: to use {key}, rebuild with DM_MFXSWITCH_IOS_PROVIDER={key}', file=sys.stderr)
        return

    provider = entry.name
    folders = {gen / 'sdk/include': headers, gen / 'MFXSwitch': assets}
    # Copy errors must fail the build so a partial snapshot cannot be shipped.
    dest = gen / 'sdk'
    for folder, entries in folders.items():
        folder.mkdir(parents=True)
        for name, source in entries:
            if source is None:
                (folder / name).mkdir()
            else:
                shutil.copyfile(source, folder / name)
    shutil.copyfile(archive, dest / 'libMFXSwitchRuntime.a')
    (dest / 'provider_id.h').write_text(f'#define DM_PROVIDER_ID "{provider}"\n')
    print('DM_MFX_CFLAGS = -DDM_MFX_IOS=1 -I"$(SRCROOT)/Gen/sdk" -I"$(SRCROOT)/Gen/sdk/include"')
    print('DM_MFX_LIBS = "$(SRCROOT)/Gen/sdk/libMFXSwitchRuntime.a" -framework Foundation -framework Metal -lc++ -lz')
    print(f'MFXSwitch: linking {provider}', file=sys.stderr)


if __name__ == '__main__':
    registry = Path('Library/Application Support/MFXSwitch')
    prepare(Path.home() / registry, Path('Gen'))
