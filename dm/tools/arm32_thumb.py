"""Follow ARM BLX-immediate calls into Thumb code. Normalize ordinary Thumb
instructions to ARM for arm32_xlate, keeping the original PCs for interworking."""
import re
import struct
import subprocess
import sys

import capstone
import nso

REG = dict(sp=13, lr=14, pc=15, ip=12, fp=11, sl=10, sb=9, **{f'r{i}': i for i in range(13)})
COND = 'eq ne hs lo mi pl vs vc hi ls ge lt gt le'.split()


def number(s):
    return int(s.lstrip('#'), 0)


def roots(text):
    # Inline literals also decode as BLX. Only follow calls to a Thumb function
    # prologue saving LR. Further direct calls are known from the Thumb CFG.
    for match in re.finditer(b'[\\xfa\\xfb]', text):
        at = match.start() - 3
        if at < 0 or at % 4: continue
        w, = struct.unpack_from('<I', text, at)
        target = at + 8 + ((w & 0xffffff) << 2) + ((w >> 23) & 2) - ((w & 0x800000) << 3)
        if 0 <= target <= len(text) - 4 and (text[target + 1] == 0xb5 or
                (text[target:target + 2] == b'\x2d\xe9' and text[target + 3] & 0x40)):
            yield target


def decode(text):
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB)
    todo = set(roots(text))
    seen = {}
    while todo:
        start = todo.pop()
        if start in seen or not 0 <= start < len(text): continue
        for pc, width, m, op in md.disasm_lite(text[start:start + 65536], start):
            if pc in seen: break
            m = m.removesuffix('.w')
            seen[pc] = width, m, op
            if m in ('b', 'bl', 'cbz', 'cbnz') or (m.startswith('b') and m[1:] in COND):
                todo.add(number(op.split(', ')[-1]))
            if m in ('tbb', 'tbh'):
                # Clang bounds the index with CMP before dispatch. TBB/TBH
                # offsets count halfwords from PC+4 even for a separate table.
                base, idx = op.strip('[]').split(', ')[:2]
                table = pc + 4 if base == 'pc' else None
                for p in range(pc - 2, max(-1, pc - 128), -2):
                    if p not in seen: continue
                    _, prev, args = seen[p]
                    if prev == 'addw' and args.startswith(base + ', pc, '):
                        table = ((p + 4) & ~3) + number(args.split(', ')[2])
                    if prev == 'cmp' and args.startswith(idx + ', #'):
                        n = number(args.split(', ')[1]) + 1
                        if table is not None and 0 < n <= 65536 and table + n * (2 if m == 'tbh' else 1) <= len(text):
                            for v in struct.unpack_from('<' + str(n) + ('B' if m == 'tbb' else 'H'), text, table):
                                todo.add(pc + 4 + 2 * v)
                        break
                break
            if m in ('b', 'bx') or (m == 'pop' and 'pc' in op): break
    # The backend lays instructions out in PC order. A gap is valid only
    # after an unconditional transfer, never as a silent skip over unknown code.
    for pc, (width, m, op) in seen.items():
        if pc + width not in seen and m not in ('b', 'bx', 'tbb', 'tbh') and not (m == 'pop' and 'pc' in op):
            raise ValueError(f'incomplete Thumb block after {pc:#x} ({m} {op})')
    return seen


def lower(width, m, op):
    """Records are (Thumb PC, operation, operand, ARM word or branch target).
    Use the ARM assembler for register aliases, IT conditions and VFP encodings."""
    args = op.split(', ')
    if m == 'b' or (m.startswith('b') and m[1:] in COND):
        return 1, 14 if m == 'b' else COND.index(m[1:]), number(op) | 1
    if m in ('bl', 'blx'):
        if op.startswith('#'): return 2, width, number(op) | (m == 'bl')
        return 3, width, REG[op]
    if m in ('cbz', 'cbnz'): return 4, REG[args[0]] | ((m == 'cbnz') << 4), number(args[1]) | 1
    if m in ('tbb', 'tbh'):
        base, idx = op.strip('[]').split(', ')[:2]
        return 5, REG[base], REG[idx] | ((m == 'tbh') << 4)
    if m == 'orn' and len(args) == 3 and all(a in REG for a in args):
        return 6, REG[args[0]], REG[args[1]] | (REG[args[2]] << 4)
    if m.startswith('it'): return 0, 0, 'nop'
    if m in ('ldrd', 'strd'):
        match = re.fullmatch(r'(\w+), (\w+), \[(\w+)(?:, #([\dxabcdef-]+))?\]', op)
        if match:
            a, b, base, disp = match.groups()
            off = int(disp or '0', 0)
            if m == 'strd' or a != base:
                return 0, 0, [f'{m[:3]} {a}, [{base}, #{off}]', f'{m[:3]} {b}, [{base}, #{off + 4}]']
    if m == 'addw': m = 'add'
    if m == 'adr': m, op = 'add', args[0] + ', pc, ' + args[1]
    if m in ('adds', 'subs', 'ands', 'orrs', 'bics', 'eors', 'add', 'sub', 'and', 'orr', 'bic', 'eor') and len(args) == 2:
        op = args[0] + ', ' + op
    return 0, int('pc' in op and ('[pc' in op or '#' in op)), m + ' ' + op


def records(seen):
    lines = ['.syntax unified', '.arm', '.text']
    for pc, insn in sorted(seen.items()):
        kind, arg, code = lower(*insn)
        for word in (code if isinstance(code, list) else [code]):
            lines.append(f'.long {pc}, {kind}, {arg}')
            lines.append(f'.long {word}' if isinstance(word, int) else word)
    # The assembler input has no symbols or relocations. Read the ELF32 .text section.
    elf = subprocess.run(['clang', '-target', 'armv7-none-eabi', '-march=armv8-a', '-mfpu=neon-fp-armv8',
                        '-x', 'assembler', '-c', '-o', '-', '-'], input='\n'.join(lines).encode(), stdout=subprocess.PIPE, check=True).stdout
    off, = struct.unpack_from('<I', elf, 32)
    size, count = struct.unpack_from('<HH', elf, 46)
    for i in range(count):
        _, typ, flags, _, start, length = struct.unpack_from('<6I', elf, off + i * size)
        if typ == 1 and flags & 4:
            if length != (len(lines) - 3) * 8: raise ValueError('unexpected Thumb record length')
            return elf[start:start + length]
    raise ValueError('no executable Thumb records')


if __name__ == '__main__':
    mod = nso.read(sys.argv[2])
    seen = decode(mod.image[:mod.text_end])
    subprocess.run([sys.argv[1], *sys.argv[2:], '--thumb'], input=records(seen) if seen else b'', check=True)
