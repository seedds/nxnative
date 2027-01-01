#!/usr/bin/env python3
"""Find Monolith's integer frame interval structurally from engine invariants.

The 32-byte interval setter saves the previous interval beside the current one
via GOT relocations. A context vtable places a 1/60-second period method three
slots before the wait method, and both wait and the duration getter read the
same interval and context globals (zero interval means two periods). Any float
margin literal loaded by wait from rodata must equal 0.997.

No whole-function hashes, build IDs, or title IDs are used; a missing or
ambiguous invariant leaves the engine untouched.
Verified across: Xenoblade Chronicles DE 1.0.0/1.1.2, Xenoblade Chronicles 2
1.0.0/2.1.0, Torna 1.0.0/2.0.1, Xenoblade Chronicles 3 1.0.0/2.2.1, and
Xenoblade Chronicles X DE 1.0.1.
"""
import struct

from loader_census import adrp, got_values, ldr64
from nso_match import Image, MatchError

RET, PERIOD, MARGIN = 0xd65f03c0, 0x3c888889, 0x3f7f3b64


def _got_refs(module, start, relocations):
    """Relative-relocation targets loaded through ADRP/LDR in one function."""
    pages, refs = {}, set()
    for ins in module.md.disasm(module.image[start:module.functions[start]], start):
        word = struct.unpack('<I', ins.bytes)[0]
        page, load = adrp(word, ins.address), ldr64(word)
        target = None
        if load and load[1] in pages:
            target = relocations.get(pages[load[1]] + load[2])
        for reg in ins.regs_access()[1]:
            name = ins.reg_name(reg)
            if name.startswith(('x', 'w')) and name[1:].isdigit(): pages.pop(int(name[1:]), None)
        if page: pages[page[0]] = page[1]
        if target is not None: refs.add(target)
        if ins.mnemonic in ('bl', 'blr'):
            for reg in range(19): pages.pop(reg, None)
        elif ins.mnemonic in ('b', 'br', 'ret'):
            pages.clear()
    return refs


def _setter_fields(module, start, relocations):
    """Execute only the setter's address loads, integer load and two stores."""
    values, writes = {}, []
    end = module.functions[start]
    for at in range(start, end, 4):
        word = struct.unpack_from('<I', module.image, at)[0]
        page, load = adrp(word, at), ldr64(word)
        if page: values[page[0]] = ('page', page[1]); continue
        if load:
            base = values.get(load[1])
            if base is None or base[0] != 'page': raise MatchError('setter has no GOT address')
            target = relocations.get(base[1] + load[2])
            if target is None: raise MatchError('setter GOT slot has no relative relocation')
            values[load[0]] = ('address', target)
            continue
        if word & 0xffc00000 == 0xb9400000:  # ldr wD,[xB,#offset]
            base = values.get((word >> 5) & 31)
            if base is None or base[0] != 'address' or (word >> 10) & 0xfff:
                raise MatchError('setter does not read the interval directly')
            values[word & 31] = ('read', base[1])
            continue
        if word & 0xffc00000 == 0xb9000000:  # str wS,[xB,#offset]
            base = values.get((word >> 5) & 31)
            if base is None or base[0] != 'address' or (word >> 10) & 0xfff:
                raise MatchError('setter does not write the interval directly')
            source = ('input', 0) if word & 31 == 0 else values.get(word & 31)
            writes.append((base[1], source))
            continue
        if word == RET and at == end - 4: continue
        raise MatchError('setter contains an unreviewed operation')
    if len(writes) != 2 or writes[0][1] != ('input', 0) or writes[1][1] != ('read', writes[0][0]):
        raise MatchError('setter does not save the old interval')
    current, previous = writes[0][0], writes[1][0]
    if previous != current + 4: raise MatchError('previous interval is not beside the current one')
    return current, previous


def _raw_setter_candidates(module):
    """32-byte functions whose instructions match ADRP/LDR setup + ldr w + str w0 + str w + ret."""
    words = module.text
    out = []
    for s, e in sorted(module.functions.items()):
        if e - s != 32:
            continue
        i = s // 4
        if (words[i + 7] == RET
                and (words[i + 4] & 0xffc00000) == 0xb9400000
                and (words[i + 5] & 0xffc0001f) == 0xb9000000
                and (words[i + 6] & 0xffc00000) == 0xb9000000):
            # Confirm the first 4 words are ADRP/LDR64 setup (either sequential or interleaved).
            adrps = sum(1 for k in range(4) if adrp(words[i + k], (i + k) * 4) is not None)
            ldrs = sum(1 for k in range(4) if ldr64(words[i + k]) is not None)
            if adrps == 2 and ldrs == 2:
                out.append(s)
    return out


def locate_interval_setter(module, *, expected_current=None):
    """Locate the unique 32-byte Monolith interval setter saving previous beside current."""
    cands = _raw_setter_candidates(module)
    relocs = got_values(module.image) if cands else {}
    hits = []
    for s in cands:
        try:
            current, _ = _setter_fields(module, s, relocs)
        except MatchError:
            continue
        if expected_current is None or current == expected_current:
            hits.append(s)
    if len(hits) != 1:
        raise MatchError(f'expected 1 Monolith interval setter, found {len(hits)}')
    return hits[0]


def setter_current_got_offsets(module, setter):
    """Return (adrp_off, ldr_off) relative to `setter` for its `current` interval GOT load."""
    pages = {}
    end = module.functions[setter]
    for at in range(setter, end, 4):
        w = struct.unpack_from('<I', module.image, at)[0]
        p = adrp(w, at)
        if p:
            pages[p[0]] = at - setter
            continue
        ld = ldr64(w)
        if ld and ld[1] in pages:
            # First store in the setter writes w0 to current; identify which register holds current.
            reg = ld[0]
            for at2 in range(at + 4, end, 4):
                w2 = struct.unpack_from('<I', module.image, at2)[0]
                if (w2 & 0xffc0001f) == 0xb9000000 and ((w2 >> 5) & 31) == reg:
                    return pages[ld[1]], at - setter
    raise MatchError(f'Monolith setter {setter:#x}: cannot resolve current GOT adrp/ldr offsets')


def _literal(img, page_at, load_at):
    page = adrp(struct.unpack_from('<I', img, page_at)[0], page_at)
    word = struct.unpack_from('<I', img, load_at)[0]
    if page is None or word & 0xffc00000 != 0xbd400000 or (word >> 5) & 31 != page[0]:
        raise MatchError('float literal has no reviewed ADRP/LDR address')
    return page[1] + ((word >> 10) & 0xfff) * 4


def _period(module, start, ro_off, data_off):
    """The context method must return exactly 1/60, including literal data."""
    size = module.functions.get(start, start) - start
    if size == 16:
        a, b, c, d = struct.unpack_from('<4I', module.image, start)
        if (a & 0xffe00000 == 0x52800000 and b & 0xffe00000 == 0x72a00000
                and a & 31 == b & 31 and c == 0x1e270000 | (a & 31) << 5 and d == RET):
            return ((a >> 5) & 0xffff) | ((b >> 5) & 0xffff) << 16 == PERIOD
    if size == 12:
        a, b, c = struct.unpack_from('<3I', module.image, start)
        if b & 31 == 0 and c == RET:
            try: literal = _literal(module.image, start, start + 4)
            except MatchError: return False
            return ro_off <= literal <= data_off - 4 and struct.unpack_from('<I', module.image, literal)[0] == PERIOD
    return False


def _wait_rodata_float_literals(module, start, ro_off, data_off):
    """Return every 32-bit float literal loaded from rodata via ADRP + LDR sD, [xB, #lo] in `start`."""
    pages, vals = {}, []
    for ins in module.md.disasm(module.image[start:module.functions[start]], start):
        w = struct.unpack('<I', ins.bytes)[0]
        p = adrp(w, ins.address)
        if (w & 0xffc00000) == 0xbd400000:
            rn = (w >> 5) & 31
            if rn in pages:
                va = pages[rn] + ((w >> 10) & 0xfff) * 4
                if ro_off <= va <= data_off - 4:
                    vals.append(struct.unpack_from('<I', module.image, va)[0])
        for reg in ins.regs_access()[1]:
            name = ins.reg_name(reg)
            if name.startswith(('x', 'w')) and name[1:].isdigit(): pages.pop(int(name[1:]), None)
        if p: pages[p[0]] = p[1]
        if ins.mnemonic in ('bl', 'blr'):
            for reg in range(19): pages.pop(reg, None)
        elif ins.mnemonic in ('b', 'br', 'ret'):
            pages.clear()
    return vals


def _is_duration_getter(module, start):
    """Verify `start` computes `context->period() * (interval or 2)` without division."""
    end = module.functions[start]
    if not (0x24 <= end - start <= 0x100):
        return False
    ws = module.text[start // 4:end // 4]
    has_blr = any((w & 0xfffffc1f) == 0xd63f0000 for w in ws)
    has_scvtf = any((w & 0xfffffc00) in (0x1e220000, 0x5e21d800) for w in ws)
    has_fmul_s0 = any((w & 0xffe0fc1f) == 0x1e200800 for w in ws)
    has_fdiv_or_ucvtf = any((w & 0xffe0fc00) == 0x1e201800 or (w & 0xfffffc00) == 0x1e230000 for w in ws)
    has_two = (any(w == 0x1e202800 for w in ws)  # fadd s0, s0, s0
               or (any((w & 0xffffffe0) == 0x1e201000 for w in ws)  # fmov sR, #2.0
                   and any((w & 0xffe00c00) == 0x1e200c00 for w in ws)))  # fcsel
    return has_blr and has_scvtf and has_fmul_s0 and has_two and not has_fdiv_or_ucvtf


def find(img, text_end, ro_off, data_off):
    """(interval offset, evidence), or (None, why); a broken match is [RED]."""
    try: module = Image(img, text_end)
    except MatchError: return None, 'no Monolith frame interval (no complete function boundaries)'
    raw_setters = _raw_setter_candidates(module)
    if not raw_setters:
        return None, 'no Monolith frame interval'
    relocations = got_values(img)
    period_fns = {s for s, e in module.functions.items() if e - s in (12, 16) and _period(module, s, ro_off, data_off)}
    vtable_waits = sorted({
        target for slot, target in relocations.items()
        if slot >= ro_off + 24 and target in module.functions and relocations.get(slot - 24) in period_fns
    })

    valid_setters, setter_errors = [], []
    for s in raw_setters:
        try:
            valid_setters.append((s, *_setter_fields(module, s, relocations)))
        except MatchError as error:
            setter_errors.append(str(error))

    if not valid_setters:
        if vtable_waits:
            return None, '[RED] Monolith frame interval: ' + '; '.join(setter_errors)
        return None, 'no Monolith frame interval'

    try:
        if len(valid_setters) != 1:
            raise MatchError(f'{len(valid_setters)} interval setters')
        setter, current, previous = valid_setters[0]
        if current & 3 or not data_off <= current <= len(img) - 8:
            raise MatchError('interval pair is outside writable module data')
        if any(struct.unpack_from('<i', img, off)[0] not in (-1, 0, 1, 2, 3, 4) for off in (current, previous)):
            raise MatchError('interval pair has unexpected initial values')

        if not vtable_waits:
            raise MatchError('wait has no context vtable with a 1/60 period')
        if len(vtable_waits) != 1:
            raise MatchError(f'{len(vtable_waits)} matching waits')
        wait = vtable_waits[0]

        wait_refs = _got_refs(module, wait, relocations)
        if current not in wait_refs:
            raise MatchError('wait and duration getter do not share the interval and context')
        for lit in _wait_rodata_float_literals(module, wait, ro_off, data_off):
            if lit != MARGIN:
                raise MatchError('wait margin literal is not 0.997')

        cur_pages = {slot & ~0xfff for slot, target in relocations.items() if target == current}
        durations = []
        words = module.text
        for s, e in sorted(module.functions.items()):
            if s in (wait, setter) or not (0x24 <= e - s <= 0x100):
                continue
            if not any((p := adrp(words[idx], idx * 4)) is not None and p[1] in cur_pages for idx in range(s // 4, e // 4)):
                continue
            if not _is_duration_getter(module, s):
                continue
            refs = _got_refs(module, s, relocations)
            if len(refs) != 2 or current not in refs:
                continue
            ctx_cand, = refs - {current}
            if ctx_cand in wait_refs:
                durations.append((s, ctx_cand))
        if len(durations) != 1:
            raise MatchError(f'{len(durations)} duration getters')
        duration, context = durations[0]
        if context & 7 or not data_off <= context <= len(img) - 8:
            raise MatchError('context pointer is outside writable module data')
        return current, f'Monolith frame interval at {current:#x}: setter {setter:#x}, duration {duration:#x}, wait {wait:#x}, context {context:#x}'
    except (MatchError, KeyError, IndexError, struct.error) as error:
        return None, f'[RED] Monolith frame interval: {error}'


if __name__ == '__main__':
    import sys
    import nso
    for path in sys.argv[1:]:
        try: mod = nso.read(path)
        except nso.Error as error: print(f'{path}\t-\t{error}'); continue
        image = bytes(mod.image) + bytes(mod.bss)
        offset, why = find(image, mod.text_end, mod.segments[1][0], mod.segments[2][0])
        print(f'{path}\t{mod.build_id[:16].hex()}\t{why}')
