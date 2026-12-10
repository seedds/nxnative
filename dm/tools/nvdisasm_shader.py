#!/usr/bin/env python3
"""One shader of a built game through NVIDIA's disassembler, nvdisasm: what the console's GPU runs, to read beside the MSL the chain made of it
(docs/reference/shaders.md, "Reading a shader with nvdisasm"). Not part of the translation chain: it decides no output and writes nothing into the build folder.

  nvdisasm_shader.py <W>/shader/pkg 0123456789abcdef             by its key (the 16 hex digits of <key>_b.metal and of the log lines; a unique prefix is enough)
  nvdisasm_shader.py <W> ps_main.bin:12                          by package file and record index; <W> is the build folder, <W>/shader or <W>/shader/pkg
  nvdisasm_shader.py <W> 0123ab -- --print-raw                   the arguments after -- go to nvdisasm (-hex, -bbcfg, --print-instruction-encoding ...)
  nvdisasm_shader.py <W> --list [<key prefix> | <file.bin>]      the shaders instead: file:index, key, stage, architecture, instruction bytes
  nvdisasm_shader.py <W> 0123ab --lima nvtools                   run nvdisasm in that Lima VM (a Mac: nvdisasm is a Linux and Windows program)
  nvdisasm_shader.py <W> 0123ab --raw /tmp/x.bin                 also write the bytes given to nvdisasm (keep them outside the repository: they are the game's code)

The packages are shader_split.py's records ('BTCDBTCD', the key at +0x08, control length +0x28, code length +0x2c, code area from +0x38, then the control section).
nvdisasm gets the instructions alone. NVN2 (Switch 2, -b SM86): the first control +0x38 bytes of the code area, a graphics, task or mesh stage without its 0x80-byte SPH;
NVN (Switch 1, -b SM53): up to the c1 segment (control +0x700), a graphics stage from +0x80 (its 0x30-byte header and 0x50-byte SPH), compute from +0x100 behind a
0x12345679 header or from +0, so that the code starts at a Maxwell control word; a VertexA / VertexB pair (control +0x748) as its two parts. Zero padding at the end is left
out. nvdisasm stops at an illegal word (data after the last instruction is one): the code is cut there and disassembled again, and a comment line says so.

nvdisasm is NVIDIA's (the cuda-nvdisasm package of the CUDA toolkit, under NVIDIA's licence) and is not part of this repository. CUDA 13 reads SM86 but no longer Maxwell, so
SM53 needs a CUDA 12 nvdisasm. Environment: NVDISASM_SM86 / NVDISASM_SM53 = the nvdisasm for that architecture, on this machine or in the VM (default nvdisasm on PATH),
NVDISASM_LIMA = the Lima VM (as --lima)."""
import argparse, mmap, os, re, shutil, struct, subprocess, sys, tempfile
from typing import NoReturn
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'gfx', 'tools'))
import dmsh_ampere   # noqa: E402  (what the shader build reads of an NVN2 control section)

MARKER, CTL_MAGIC, GFX_MAGIC, CS_MAGIC = b'BTCDBTCD', bytes.fromhex('34127698'), bytes.fromhex('78563412'), bytes.fromhex('79563412')
STAGES = ('vs', 'hs', 'ds', 'gs', 'ps', 'cs', 'ts', 'ms')   # a package file's name starts with its stage (shader_split.py); 'rt' records are RTCore modules (dmsh_rt.py), not one program
STEP = {'SM86': 16, 'SM53': 32}   # an Ampere instruction; a Maxwell bundle (a control word and three instructions)
# In the VM: the code comes on stdin into a temporary file, which is removed after; "$@" is nvdisasm and its arguments
LIMA_SCRIPT = 'f=$(mktemp) || exit 1; cat > "$f"; "$@" "$f"; r=$?; rm -f "$f"; exit $r'


def red(msg) -> NoReturn: sys.exit('[RED] ' + msg)


def package_dir(path):
    """<build>/shader/pkg, <shader folder>/pkg or the package folder itself"""
    for p in (os.path.join(path, 'shader', 'pkg'), os.path.join(path, 'pkg'), path):
        if os.path.isdir(p) and any(n.endswith('.bin') for n in os.listdir(p)): return p
    red(f'no shader packages (*.bin) in {path}, {path}/pkg or {path}/shader/pkg')


def records(path, want=lambda i, key: True):
    """Yield (index, key, code area, control section) for each record of a package file that want(index, key) takes.
    Streamed through a read-only mapping so only one matching record is held in memory at a time (a package can be several GB)."""
    with open(path, 'rb') as f:
        n = os.fstat(f.fileno()).st_size
        if not n: return
        with mmap.mmap(f.fileno(), n, access=mmap.ACCESS_READ) as m:
            offs = [x.start() for x in re.finditer(MARKER, m)] + [n]
            for i, (o, e) in enumerate(zip(offs, offs[1:])):
                key = m[o + 8:o + 16].hex()
                if not want(i, key): continue
                cl, kl = struct.unpack_from('<2I', m, o + 0x28) if e - o >= 0x38 else (0, 0)
                code_end = min(o + 0x38 + kl, e)
                ctl_end = min(code_end + cl, e)
                yield i, key, m[o + 0x38:code_end], m[code_end:ctl_end]


def vertex_ab(code, ctl):
    """[VertexA, VertexB] instructions of a two-part Maxwell vertex shader (shader type 0 in SPH word 0, the parts' SPH offsets and lengths at control +0x748, as dmsh_build.py
    vertex_ab reads them), or None"""
    if len(code) < 0x80 or len(ctl) < 0x760 or code[:4] != GFX_MAGIC: return None
    w0 = struct.unpack_from('<I', code, 0x30)[0]
    if w0 & 0x1f != 1 or (w0 >> 10) & 0xf != 0: return None
    a_sph, a_len, _, b_sph, b_len, _ = struct.unpack_from('<6I', ctl, 0x748)
    if a_sph != 0x30 or a_len < 0x50 or b_len < 0x50 or b_sph < a_sph + a_len or b_sph + b_len > len(code): return None
    return [code[a_sph + 0x50:a_sph + a_len], code[b_sph + 0x50:b_sph + b_len]]


def programs(code, ctl, stage):
    """[(part name, architecture, the instruction bytes nvdisasm reads)] of a record; ValueError when it holds none this tool reads"""
    if ctl[:4] != CTL_MAGIC: raise ValueError('no control section where the record header says')
    if stage not in STAGES: raise ValueError(f'stage {stage}: not one program')
    if dmsh_ampere.is_nvn2(ctl):
        if len(ctl) > 0x56 and ctl[0x56] == 8: raise ValueError('stage rt: not one program')
        code = code[:dmsh_ampere.inst_len(ctl)]   # the instructions, the SPH included; the c1 segment follows
        return [('', 'SM86', code if stage == 'cs' else code[0x80:])]
    if len(ctl) < 0x708: raise ValueError('control section shorter than NVN\'s')
    if stage == 'vs' and (ab := vertex_ab(code, ctl)): return [('VertexA', 'SM53', ab[0]), ('VertexB', 'SM53', ab[1])]
    c1 = struct.unpack_from('<I', ctl, 0x700)[0]   # where the c1 constant segment starts in the code area, after the instructions
    if 0 < c1 <= len(code): code = code[:c1]
    if stage != 'cs': return [('', 'SM53', code[0x80:])]
    return [('', 'SM53', code[0x100:] if code[:4] == CS_MAGIC else code)]


def find(pkg, what):
    """Yield (file, index, key, code, control) matching a key (or a prefix of one), file.bin or file.bin:index; all of them for None"""
    m = re.fullmatch(r'(.+\.bin)(?::(\d+))?', what or '')
    if m:
        base = os.path.basename(m[1])
        f = os.path.join(pkg, base)
        if not os.path.isfile(f): red(f'no package {base} in {pkg}')
        idx = None if m[2] is None else int(m[2])
        for i, k, c, t in records(f, lambda i, k: idx is None or i == idx):
            yield base, i, k, c, t
        return
    if what and not re.fullmatch(r'[0-9a-fA-F]{1,16}', what): red(f'{what}: give a shader key (hex), file.bin or file.bin:index')
    prefix = what.lower() if what else ''
    for name in sorted(n for n in os.listdir(pkg) if n.endswith('.bin')):
        for i, k, c, t in records(os.path.join(pkg, name), lambda i, k: not prefix or k.startswith(prefix)):
            yield name, i, k, c, t


def tool(arch):
    return os.environ.get('NVDISASM_' + arch) or 'nvdisasm'


def run(code, arch, lima, extra):
    """nvdisasm -b <arch> <extra> on the code: on this machine through a temporary file, or in the Lima VM with the code on stdin → CompletedProcess (text)"""
    cmd = [tool(arch), '-b', arch, *extra]
    if lima:
        if not shutil.which('limactl'): red('limactl not found: install Lima (brew install lima), or run nvdisasm on this machine without --lima')
        r = subprocess.run(['limactl', 'shell', '--workdir', '/', lima, '--', 'sh', '-c', LIMA_SCRIPT, 'nvdisasm_shader', *cmd], input=code, capture_output=True)
        if r.returncode == 127: red(f'{cmd[0]} not found in the VM {lima}: install cuda-nvdisasm there, or name it with NVDISASM_{arch} (docs/reference/shaders.md)')
    else:
        if not shutil.which(cmd[0]): red(f'{cmd[0]} not found: put CUDA\'s nvdisasm on PATH or name it with NVDISASM_{arch}; on a Mac, run it in a Linux VM with --lima <VM> (docs/reference/shaders.md)')
        fd, path = tempfile.mkstemp(suffix='.bin')   # closed before nvdisasm opens it (Windows)
        try:
            with os.fdopen(fd, 'wb') as f: f.write(code)
            r = subprocess.run(cmd + [path], capture_output=True)
        finally:
            os.unlink(path)
    return subprocess.CompletedProcess(r.args, r.returncode, r.stdout.decode(errors='replace'), r.stderr.decode(errors='replace'))


def disassemble(code, arch, lima=None, extra=()):
    """(nvdisasm's output, comment lines, final code bytes): the zero padding at the end is left out (nvdisasm takes an all-zero word for an illegal instruction), and where
    nvdisasm stops at an illegal word the code is cut there (an instruction or bundle boundary) and disassembled again"""
    step, notes = STEP[arch], []
    if len(code) % step: notes.append(f'0x{len(code) % step:x} bytes past the last whole instruction left out'); code = code[:len(code) // step * step]
    end = len(code)
    while end >= step and not any(code[end - step:end]): end -= step
    if end < len(code): notes.append(f'0x{len(code) - end:x} bytes of zero padding left out'); code = code[:end]
    if not code: red('no instructions')
    while True:
        r = run(code, arch, lima, list(extra))
        bad = re.search(r'at address 0x([0-9a-fA-F]+)', r.stderr)
        cut = int(bad[1], 16) // step * step if r.returncode and bad else 0
        if not 0 < cut < len(code): break
        notes.append(f'nvdisasm: {r.stderr.strip().splitlines()[0]}; the code is cut at 0x{cut:x} of 0x{len(code):x} (data after the last instruction, or a word it does not know)')
        code = code[:cut]
    if r.returncode:
        if 'is not defined for option' in r.stderr and arch == 'SM53': red(f'{tool(arch)} does not read Maxwell (CUDA 13 dropped it): name a CUDA 12 nvdisasm with NVDISASM_SM53')
        red(f'nvdisasm failed: {r.stderr.strip() or r.stdout.strip()}')
    return r.stdout, notes, code


def raw_path(path, part):
    if not part: return path
    root, ext = os.path.splitext(path)
    return f'{root}_{part}{ext}'


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    extra = argv[argv.index('--') + 1:] if '--' in argv else []
    argv = argv[:argv.index('--')] if '--' in argv else argv
    ap = argparse.ArgumentParser(description=(__doc__ or '').split('\n\n')[0], formatter_class=argparse.RawDescriptionHelpFormatter, epilog=(__doc__ or '').split('\n\n', 1)[-1])
    ap.add_argument('build', help='the build folder, its shader folder or the package folder')
    ap.add_argument('shader', nargs='?', help='a key (or a unique prefix), file.bin:index (with --list also file.bin)')
    ap.add_argument('--lima', default=os.environ.get('NVDISASM_LIMA'), metavar='VM', help='run nvdisasm in this Lima VM')
    ap.add_argument('--raw', metavar='OUT', help='also write the instruction bytes given to nvdisasm to OUT (OUT_VertexA / OUT_VertexB for a two-part vertex shader)')
    ap.add_argument('--list', action='store_true', help='list the shaders instead')
    a = ap.parse_args(argv)
    pkg = package_dir(a.build)
    if a.list:
        for name, i, key, code, ctl in find(pkg, a.shader):
            try: parts = programs(code, ctl, name[:2]); arch, size = parts[0][1], '+'.join(str(len(p[2])) for p in parts)
            except ValueError as e: arch, size = '-', str(e)
            print(f'{name}:{i}\t{key}\t{name[:2]}\t{arch}\t{size}')
        return
    if not a.shader or a.shader.endswith('.bin'): ap.error('give a shader key or file.bin:index (or --list)')
    hits = list(find(pkg, a.shader))
    if not hits: red(f'no shader {a.shader} in {pkg}')
    if len({k for _, _, k, _, _ in hits}) > 1: red(f'{a.shader} names {len(hits)} shaders: ' + ', '.join(f'{n}:{i} {k}' for n, i, k, _, _ in hits[:8]))
    name, i, key, code, ctl = hits[0]
    try: parts = programs(code, ctl, name[:2])
    except ValueError as e: red(f'{name}:{i} ({key}): {e}')
    for part, arch, inst in parts:
        out, notes, used = disassemble(inst, arch, a.lima, extra)
        if a.raw:
            with open(raw_path(a.raw, part), 'wb') as f: f.write(used)
        print(f'// {name}:{i} key {key}, stage {name[:2]}{" " + part if part else ""}, {arch}, 0x{len(inst):x} instruction bytes')
        for n in notes: print('// ' + n)
        sys.stdout.write(out)


if __name__ == '__main__':
    try:
        main()
    except BrokenPipeError:   # | head
        sys.stderr.close()
