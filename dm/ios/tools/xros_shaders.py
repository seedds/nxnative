#!/usr/bin/env python3
# Retarget a Mac shader library to visionOS metallibs. Not part of the shader chain: it decides no chain output and does not call ios_metal.compile.
# Walks the Mac library (a folder, or the shader_lib image beside it) for .metal sources, compiles each for visionOS, and writes a metallib whose stem matches the source.
# Copies inputs.tsv and the other .tsv and .json tables the host reads (not *_b_build.json). Does not copy a Mac .metallib or the .metal source: a Mac or iOS metallib does not load on visionOS.
# A library with no .metal sources fails. NVN libraries ship the translated source beside each variant. A Vulkan or GL library is often one metallib with no source, and this pack stops rather than ship that file.
# Usage: xros_shaders.py <mac-lib> <out-dir>
#   mac-lib  sh/cache/b-<chain>, sh/vk, or sh/gl (the folder, or the path whose .img shader_lib.view reads)
#   out-dir  sh/xros/b-<chain>, sh/xros/vk, or sh/xros/gl
import os, shutil, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '../../tools'))
import ios_metal
import shader_lib

XROS_TARGET = 'air64-apple-xros27.0'
FLAGS = [f for f in ios_metal.IOS_FLAGS if f != ios_metal.IOS_MIN_FLAG] + ['-O1', '-fpreserve-invariance', '-fwrapv', *ios_metal.DEPTH]


def metal_names(lib):
    """File names of the .metal sources. shader_lib.view reads a folder or the image beside it the same way. Bytes stay on disk until that one source is compiled."""
    return sorted(p.name for p in shader_lib.view(lib).glob('*.metal'))


def tables(lib):
    """Host tables to copy: every .tsv, and every .json except the build report."""
    view = shader_lib.view(lib)
    out = []
    for path in view.iterdir():
        name = path.name
        if name.endswith('.tsv') or (name.endswith('.json') and not name.endswith('_b_build.json')):
            out.append((name, path.read_bytes()))
    return out


def compile_one(name, data, out_dir):
    """One .metal source → out_dir/<stem>.metallib. Returns an error string, or None."""
    stem = name[:-6] if name.endswith('.metal') else name
    flags = list(FLAGS)
    if ios_metal.METAL4 in data: flags.append(ios_metal.METAL4_FLAG)
    with tempfile.TemporaryDirectory(prefix='xros-') as td:
        src = os.path.join(td, name)
        air = os.path.join(td, stem + '.air')
        with open(src, 'wb') as f: f.write(data)
        cmd = ['xcrun', '-sdk', 'xros', 'metal', '-c', '-target', XROS_TARGET, *flags, '-o', air, src]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            return f'{name} did not compile ({" ".join(cmd)})\n{r.stderr.strip()}'
        lib = os.path.join(out_dir, stem + '.metallib')
        link = ['xcrun', '-sdk', 'xros', 'metallib', '-o', lib, air]
        r = subprocess.run(link, capture_output=True, text=True)
        if r.returncode:
            return f'{name} did not link ({" ".join(link)})\n{r.stderr.strip()}'
    return None


def no_source(lib):
    return (f'xros_shaders: {lib} has no .metal sources to retarget. visionOS cannot load a Mac or iOS metallib. '
            'An NVN library ships a .metal source beside each variant; a Vulkan or GL library is often one metallib without those sources, so this pack stops')


def retarget(lib, out_dir):
    names = metal_names(lib)
    if not names: raise SystemExit(no_source(lib))
    if os.path.isdir(out_dir): shutil.rmtree(out_dir)
    os.makedirs(out_dir)
    jobs = os.cpu_count() or 4
    errors = []
    done = 0

    def one(name):
        data = (shader_lib.view(lib) / name).read_bytes()
        return compile_one(name, data, out_dir)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for fut in as_completed(pool.submit(one, name) for name in names):
            err = fut.result()
            done += 1
            if err: errors.append(err)
            if done == len(names) or done % 100 == 0:
                print(f'xros_shaders: {done}/{len(names)} {os.path.basename(out_dir)}', file=sys.stderr)
    if errors:
        shutil.rmtree(out_dir, ignore_errors=True)
        raise SystemExit('xros_shaders: ' + errors[0])
    for name, data in tables(lib):
        with open(os.path.join(out_dir, name), 'wb') as f: f.write(data)
    print(f'xros_shaders: {len(names)} libraries in {out_dir}', file=sys.stderr)


def main(argv):
    if len(argv) != 2: raise SystemExit('usage: xros_shaders.py <mac-lib> <out-dir>')
    retarget(argv[0], argv[1])


if __name__ == '__main__': main(sys.argv[1:])
