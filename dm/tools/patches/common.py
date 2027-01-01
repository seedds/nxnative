"""Shared ARM64 instruction decoding, string/branch scanning, and register-liveness helpers for rewriter patches."""

import struct

from loader_census import adrp
from nso_match import MatchError, _relative, _signed


def _reg_num(name):
    if name in ('fp', 'x29', 'w29'): return 29
    if name in ('lr', 'x30', 'w30'): return 30
    if len(name) >= 2 and name[0] in ('x', 'w') and name[1:].isdigit():
        n = int(name[1:])
        if 0 <= n <= 30: return n
    return None


def _fn_written_regs(module, start, end):
    """Return (words, written_sets) for [start:end], treating bl/blr as clobbering x0..x18 and x30."""
    code = bytes(module.image[start:end])
    words = list(struct.unpack('<' + 'I' * (len(code) // 4), code))
    insns = list(module.md.disasm(code, start))
    if len(insns) * 4 != len(code):
        raise MatchError(f'undecodable instruction in function at {start:#x}')
    written = []
    for ins in insns:
        out = set()
        if ins.mnemonic in ('bl', 'blr'):
            out.update(range(19))
            out.add(30)
        _, ws = ins.regs_access()
        for r in ws:
            n = _reg_num(ins.reg_name(r))
            if n is not None: out.add(n)
        written.append(out)
    return words, written


def _dec_ldr_x_imm(w):
    if w & 0xffc00000 == 0xf9400000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 8
    return None


def _dec_ldr_w_imm(w):
    if w & 0xffc00000 == 0xb9400000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
    return None


def _dec_ldrsw_imm(w):
    if w & 0xffc00000 == 0xb9800000: return w & 31, (w >> 5) & 31, ((w >> 10) & 0xfff) * 4
    return None


def _dec_ldr_x_pre(w):
    if w & 0xffe00c00 == 0xf8400c00: return w & 31, (w >> 5) & 31, _signed((w >> 12) & 0x1ff, 9)
    return None


def _dec_ldr_w_pre(w):
    if w & 0xffe00c00 == 0xb8400c00: return w & 31, (w >> 5) & 31, _signed((w >> 12) & 0x1ff, 9)
    return None


def _dec_add_x_imm(w):
    if w & 0xff800000 == 0x91000000:
        imm = (w >> 10) & 0xfff
        if w & (1 << 22): imm <<= 12
        return w & 31, (w >> 5) & 31, imm
    return None


def _dec_mov_x(w):
    if w & 0xffe0ffe0 == 0xaa0003e0 and (w & 31) != 31: return w & 31, (w >> 16) & 31
    return None


def _dec_mov_w(w):
    if w & 0xffe0ffe0 == 0x2a0003e0: return w & 31, (w >> 16) & 31
    return None


def _dec_movz_w(w):
    if w & 0xffe00000 == 0x52800000: return w & 31, (w >> 5) & 0xffff
    return None


def _dec_smaddl(w):
    if w & 0xffe08000 == 0x9b200000: return w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 10) & 31
    return None


def _dec_umaddl(w):
    if w & 0xffe08000 == 0x9ba00000: return w & 31, (w >> 5) & 31, (w >> 16) & 31, (w >> 10) & 31
    return None


def _is_branch_or_call(w):
    return (w & 0x7c000000 == 0x14000000           # b / bl
            or w & 0xff000010 == 0x54000000        # b.cond
            or w & 0x7e000000 == 0x34000000        # cbz / cbnz
            or w & 0x7e000000 == 0x36000000        # tbz / tbnz
            or w & 0xfffffc1f == 0xd63f0000        # blr
            or w & 0xfffffc1f == 0xd61f0000        # br
            or w & 0xfffffc1f == 0xd65f0000)       # ret


def _entry_x0_regs(words, written):
    """Return per-instruction sets of GP registers guaranteed to hold entry x0 before each instruction executes."""
    n = len(words)
    if n == 0: return []
    in_sets: list[frozenset[int] | None] = [None] * n
    in_sets[0] = frozenset((0,))
    work = [0]
    has_ind_br = False

    def run():
        nonlocal has_ind_br
        while work:
            k = work.pop()
            cur = in_sets[k]
            assert cur is not None
            w = words[k]
            mv = _dec_mov_x(w)
            if mv is not None and mv[0] != 31 and mv[1] in cur:
                out = cur | {mv[0]}
            else:
                out = cur - written[k]
            if w & 0xfc000000 == 0x14000000:                         # b target
                tgt = k + _signed(w & 0x3ffffff, 26)
                succs = (tgt,) if 0 <= tgt < n else ()
            elif w & 0xfffffc1f == 0xd61f0000:                       # br xN (jump table or tail call)
                has_ind_br = True
                succs = ()
            elif w & 0xfffffc1f == 0xd65f0000 or w & 0xffe0001f == 0xd4200000:   # ret / brk
                succs = ()
            elif w & 0xff000010 == 0x54000000 or w & 0x7e000000 == 0x34000000:   # b.cond / cbz / cbnz
                tgt = k + _signed((w >> 5) & 0x7ffff, 19)
                succs = tuple(s for s in (k + 1, tgt) if 0 <= s < n)
            elif w & 0x7e000000 == 0x36000000:                       # tbz / tbnz
                tgt = k + _signed((w >> 5) & 0x3fff, 14)
                succs = tuple(s for s in (k + 1, tgt) if 0 <= s < n)
            else:
                succs = (k + 1,) if k + 1 < n else ()
            for s in succs:
                prev = in_sets[s]
                nxt = out if prev is None else (prev & out)
                if nxt != prev:
                    in_sets[s] = nxt
                    work.append(s)

    run()
    if has_ind_br:
        # Any otherwise-unreachable block could be a jump-table target; propagate empty entry state from it.
        for k in range(n):
            if in_sets[k] is None:
                in_sets[k] = frozenset()
                work.append(k)
        run()
    return [s if s is not None else frozenset() for s in in_sets]


def _find_cstring(image, text_end, text):
    """Unique offset of NUL-terminated ASCII string `text` at or after text_end."""
    needle = text + b'\0'
    hits = []
    pos = text_end
    while True:
        idx = image.find(needle, pos)
        if idx < 0:
            break
        if idx == text_end or image[idx - 1] == 0:
            hits.append(idx)
        pos = idx + 1
    if len(hits) != 1:
        raise MatchError(f'{len(hits)} {text.decode("ascii")!r} strings (need exactly one)')
    return hits[0]


def _bl_target(w, pc):
    if (w & 0xfc000000) != 0x94000000:
        return None
    imm = w & 0x3ffffff
    if imm & (1 << 25):
        imm -= 1 << 26
    return pc + imm * 4


def _is_branch_or_ret(w):
    if (w & 0x7c000000) == 0x14000000:  # b / bl
        return True
    if (w & 0xff000010) == 0x54000000:  # b.cond
        return True
    if (w & 0x7e000000) in (0x34000000, 0x36000000):  # cbz/cbnz/tbz/tbnz
        return True
    if w in (0xd65f03c0, 0xd65f0bff, 0xd65f0fff):  # ret / retaa / retab
        return True
    return (w & 0xfffffc1f) in (0xd61f0000, 0xd63f0000)  # br / blr


def _find_string_refs(words, start_word, end_word, target_va, dst_reg=None):
    """[(start_pc, end_pc), ...] loading target_va via adrp+add or adr (optionally constrained to dst_reg)."""
    page, lo = target_va & ~0xfff, target_va & 0xfff
    refs = []
    for i in range(start_word, end_word):
        w = words[i]
        pc = i * 4
        if (w & 0x9f000000) == 0x10000000:  # adr xD, imm
            immlo = (w >> 29) & 3
            immhi = (w >> 5) & 0x7ffff
            imm = (immhi << 2) | immlo
            if imm & (1 << 20):
                imm -= 1 << 21
            if pc + imm == target_va and (dst_reg is None or (w & 31) == dst_reg):
                refs.append((pc, pc))
            continue
        p = adrp(w, pc)
        if p is None or p[1] != page:
            continue
        rd = p[0]
        for j in range(i + 1, min(i + 9, end_word)):
            u = words[j]
            if ((u & 0xffc00000) == 0x91000000 and ((u >> 5) & 31) == rd
                    and ((u >> 10) & 0xfff) == lo and (dst_reg is None or (u & 31) == dst_reg)):
                refs.append((pc, j * 4))
                break
            # Stop at direct branches / calls or overwrites of the base register.
            if _is_branch_or_ret(u):
                break
            if adrp(u, j * 4) is not None and (u & 31) == rd:
                break
    return refs


def _find_x2_string_refs(words, start_word, end_word, target_va):
    """[(adrp_pc, add_pc), ...] for adrp xR, page; ... add x2, xR, #lo loading target_va into x2."""
    return _find_string_refs(words, start_word, end_word, target_va, dst_reg=2)


_ktgl_flag_only_ops = frozenset(('cmp', 'cmn', 'tst', 'fcmp', 'fcmpe', 'ccmp', 'ccmn'))
_ktgl_flag_readers = frozenset((
    'b.eq', 'b.ne', 'b.cs', 'b.hs', 'b.cc', 'b.lo', 'b.mi', 'b.pl',
    'b.vs', 'b.vc', 'b.hi', 'b.ls', 'b.ge', 'b.lt', 'b.gt', 'b.le',
    'csel', 'csinc', 'csinv', 'csneg', 'cset', 'csetm', 'cinc', 'cinv', 'cneg',
    'ccmp', 'ccmn', 'fcsel', 'fccmp', 'fccmpe', 'adc', 'adcs', 'sbc', 'sbcs',
    'ngc', 'ngcs', 'mrs',
))


def _ktgl_gpr_num(name):
    if len(name) >= 2 and name[0] in ('x', 'w') and name[1:].isdigit():
        return int(name[1:])
    return None


def _ktgl_op_gprs(op):
    rd, wr = op.regs_access()
    rset = {n for r in rd if (n := _ktgl_gpr_num(op.reg_name(r))) is not None}
    if op.mnemonic in _ktgl_flag_only_ops:
        wset = set()
    else:
        wset = {n for r in wr if (n := _ktgl_gpr_num(op.reg_name(r))) is not None}
    return rset, wset


def _ktgl_reg_dead_at(fn, ops, start_idx, reg_num):
    """True when no intra-function path from start_idx reads x/w<reg_num> before overwriting it or returning."""
    n = len(ops)
    seen, stack = set(), [start_idx]
    while stack:
        i = stack.pop()
        if i in seen or not 0 <= i < n:
            continue
        seen.add(i)
        op = ops[i]
        rset, wset = _ktgl_op_gprs(op)
        if reg_num in rset:
            return False
        if reg_num in wset:
            continue
        mn = op.mnemonic
        if mn in ('ret', 'retaa', 'retab'):
            continue
        if mn == 'br':
            return False
        if mn in ('bl', 'blr') and reg_num < 19:
            continue
        br = _relative(fn.words[i])
        if br:
            tgt = (op.address + br[1] - fn.start) // 4
            if mn == 'b':
                if not 0 <= tgt < n:
                    return False
                stack.append(tgt)
            else:
                if 0 <= tgt < n:
                    stack.append(tgt)
                stack.append(i + 1)
        else:
            stack.append(i + 1)
    return True
