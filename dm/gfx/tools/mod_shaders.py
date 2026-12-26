#!/usr/bin/env python3
"""The shaders of RomFS mod folders, for a split beside the game's own (shader_split.py, whose readers this uses unchanged).

  mod_shaders.py --write-mod-shaders <out.json> <RomFS list> <main list> <mod folder list>    (the lists are JSON)
  mod_shaders.py --mod-shaders <out.json> <shader_split.py arguments>                         the split, with those shaders in it

The split takes the file, not the folders: a mod that changes no shader leaves the split and all it feeds as they are.
"""
import concurrent.futures as cf
import json
import os
import sys

import shader_split

import nso    # shader_split puts its folder on the path
import uepak

MODS_SOURCE = '/mods/'


def unity_common_strings(img):
    import unityfs
    try: return unityfs.common_strings(img)
    except ValueError: return None   # not a Unity game


def mod_files(mods_v):
    """The files of RomFS mod folders, the first folder winning where two hold the same path, as the host layers them."""
    chosen = {}
    for folder in mods_v:
        for path, rel in shader_split.source_files(folder): chosen.setdefault(rel, path)
    return [(path, MODS_SOURCE.strip('/') + '/' + rel) for rel, path in sorted(chosen.items())]


def scan(files, romfs_v, main_v, roots, zdicts, common):
    """shader_split.scan_file's results over the files, in the split's own two passes: a Unity file without type trees is read again with the ones the others carry."""
    jobs = int(os.environ.get('J', '8'))
    yaz0_ok = shader_split._YAZ0_NATIVE and shader_split.yaz0_native() is not None

    def pool(trees):
        return cf.ProcessPoolExecutor(jobs, initializer=shader_split._pool_init, initargs=(common, trees, zdicts, roots, yaz0_ok, shader_split.TARGET_NVN2))

    with pool({}) as ex:
        paths = list(dict.fromkeys(p for p, _ in files))
        batches = (paths[i:i + 2048] for i in range(0, len(paths), 2048))
        heads = dict(zip(paths, (head for batch in ex.map(shader_split.file_heads, batches) for head in batch)))
        with shader_split.reuse_descriptors(roots):
            big, small = shader_split.plan_jobs(files, heads, romfs_v, main_v)
        n = len(big) + len(small)
        results = shader_split.pooled(ex, big, n) + shader_split.pooled(ex, small, n, len(big), chunk=16)
    trees, defer = {}, []
    for *_, extra in results:
        if isinstance(extra, shader_split.DeferredUnity):
            defer.append(extra.args)
            trees.update(extra.trees)
        elif isinstance(extra, dict): trees.update(extra)
    if defer:
        import unityfs
        results = [(*found, {}) if isinstance(extra, shader_split.DeferredUnity) else (*found, extra) for *found, extra in results]
        for k in unityfs.KNOWN_TREES: trees.setdefault(k, unityfs.known_tree(*k))
        with pool(trees) as ex: results += ex.map(shader_split.scan_file, defer)
    return results


def write_mod_shaders(out, romfs_v, main_v, mods_v):
    """The same shaders give the same bytes, whatever else the folders hold."""
    shader_split.TARGET_NVN2 = shader_split.sdk_target_nvn2(main_v)
    zdicts = {k: v for r in [*romfs_v, *reversed(mods_v)] for k, v in shader_split.zs_dicts(r).items()}
    results = scan(mod_files(mods_v), mods_v, main_v, romfs_v + mods_v, zdicts, unity_common_strings(shader_split.nso_image(main_v[0])))
    unread = [extra[1] for *_, extra in results if isinstance(extra, tuple)]
    unread += [f'{rel}: Unity serialized file without type trees' for rel, _, _, extra in results if isinstance(extra, shader_split.DeferredUnity)]
    unread += [f'{folder}: Unreal shader code archives' for folder in mods_v if uepak.unreal_paks(folder, inline=False, mains=main_v) or uepak.io_shader_tocs(folder)]
    keys, pairs, _ = shader_split.merge_keys(results)
    shaders = [(where, stage, ctl.hex(), code.hex()) for _, (where, stage, ctl, code) in sorted(keys.items())]
    with open(out, 'w') as f: json.dump({'shaders': shaders, 'pairs': sorted(pairs)}, f)
    print(f'mod shaders: {len(shaders)}; unread: {len(unread)}' + (f' (first: {unread[0]})' if unread else ''))


def read_mod_shaders(path):
    with open(path) as f: mods = json.load(f)
    found = [(where, stage, bytes.fromhex(ctl), bytes.fromhex(code)) for where, stage, ctl, code in mods['shaders']]
    return shader_split.uniq_keys(found), {tuple(pair) for pair in mods['pairs']}


def split_with_mods(path, args):
    """shader_split.main() with the mods' shaders after the game's and its DLC's, which keep any key they share, and before the play captures."""
    found, mod_pairs = read_mod_shaders(path)
    merge = shader_split.merge_keys

    def merge_with_mods(results, registered=None):
        played = [r for r in results if r[0] == 'glslc_play']
        game = [r for r in results if r[0] != 'glslc_play']
        owned = merge(game, registered)[0]
        for key, shader in found.items():
            if key in owned and not shader_split.same_shader(owned[key][2:4], shader[2:4]):
                shader_split.red(f'key {key} is the same but the control section or code area differs ({shader[0]} / {owned[key][0]})')
        only_mods = {key: shader for key, shader in found.items() if key not in owned}
        return merge([*game, ('mods', only_mods, mod_pairs, {}), *played], registered)

    shader_split.merge_keys = merge_with_mods
    sys.argv = [shader_split.__file__, *args]
    shader_split.main()


def main():
    args = sys.argv[1:]
    if len(args) == 5 and args[0] == '--write-mod-shaders': write_mod_shaders(args[1], *map(json.loads, args[2:5]))
    elif len(args) > 2 and args[0] == '--mod-shaders': split_with_mods(args[1], args[2:])
    else: sys.exit(__doc__)


if __name__ == '__main__':
    try: main()
    except nso.Error as e: shader_split.red(str(e))
