"""Conservative function matching for opt-in patches across game updates.

Fingerprints cover an entire unwind function, its internal branches, constants and
registers, and the bodies (or imported names) of its direct callees. Only relocation
addresses are normalized. This is code identity evidence, not proof that an updated
game still needs a workaround; enrolling a patch requires checking that assumption.
A rule covers one function ({name, size, fingerprints, cuts}) or several that must change
together ({name, functions: [{size, fingerprints, cuts}, ...]}): a multi-function rule
applies only when every one of its functions matches, never in part.
A cut rule can also anchor on the unique caller of a named import ({name, calls, find[, alias_only]}),
where find(fn) verifies the build's code and returns function-relative cuts or raises MatchError,
or on an image-wide locator ({name, locate[, alias_only]}), where locate(module) verifies the build's
code and data and returns (start, cuts) for a verified unwind function or raises MatchError.
A rule can identify a short callee through a direct call in a uniquely matched
caller ({called_by: {size, fingerprints, call}}), checking the callee's own
fingerprint and original bytes at the resolved target.
A frame-step rule ({name, size, fingerprints, stub}; patch_nso.py MATCH_FRAME_STEP) locates
one function the same way and hands its start to the stub, which writes its sites there.
A rule can supply find(fn) to check the code and data its stub depends on, starting
at the fingerprinted function or at the unique caller of a named import (calls).
It returns the operands for the stub or raises MatchError before any site is written.
No fuzzy matching or guessed function boundaries; every locator finds exactly one place
with its assumptions checked, or none.
"""
import bisect
import hashlib
import json
import struct

from nso_code import fde_ranges


class MatchError(ValueError):
    pass


TRAP_WORD, BRK = 0xe7ffdefe, 0xd4200000  # the word some compilers leave after a call that does not return, which Capstone cannot decode; brk #0


def _signed(n, bits):
    return n - (1 << bits) if n & (1 << (bits - 1)) else n


def adrp_add_target(img, at):
    """Decode `adrp xR, page; add xR, xR, #imm` at module offset `at`, or return None."""
    w0, w1 = struct.unpack_from('<II', img, at)
    if (w0 & 0x9f000000) != 0x90000000 or (w1 & 0xff800000) != 0x91000000:
        return None
    rd = w0 & 0x1f
    if (w1 & 0x1f) != rd or ((w1 >> 5) & 0x1f) != rd:
        return None
    imm = ((w0 >> 5) & 0x7ffff) << 2 | ((w0 >> 29) & 3)
    page = (at & ~0xfff) + (_signed(imm, 21) << 12)
    off = (w1 >> 10) & 0xfff
    if (w1 >> 22) & 1:
        off <<= 12
    return page + off


def _relative(w):
    """(immediate-bit mask, signed byte displacement) for direct branches."""
    if w & 0x7c000000 == 0x14000000: return 0x03ffffff, _signed(w & 0x3ffffff, 26) * 4
    if w & 0xff000010 == 0x54000000 or w & 0x7e000000 == 0x34000000:
        return 0x00ffffe0, _signed((w >> 5) & 0x7ffff, 19) * 4
    if w & 0x7e000000 == 0x36000000: return 0x0007ffe0, _signed((w >> 5) & 0x3fff, 14) * 4
    return None


def _pc_relative(w):
    return _relative(w) or w & 0x1f000000 == 0x10000000 or w & 0x3b000000 == 0x18000000


def locator_searches(module):
    """Return a function bounds lookup and an aligned instruction search for this module's text."""
    img, text_end = module.image, module.text_end
    starts = sorted(module.functions)
    ends = [module.functions[s] for s in starts]

    def fn_of(addr):
        i = bisect.bisect_right(starts, addr) - 1
        if i >= 0 and starts[i] <= addr < ends[i]:
            return starts[i], ends[i]
        return None

    def scan_words(pat_words):
        pat = struct.pack('<' + 'I' * len(pat_words), *pat_words)
        hits, pos = [], img.find(pat, 0, text_end)
        while pos >= 0:
            if pos % 4 == 0:
                hits.append(pos)
            pos = img.find(pat, pos + 1, text_end)
        return hits

    return fn_of, scan_words


class Image:
    def __init__(self, image, text_end):
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM
        self.image, self.text_end = image, text_end
        self.md = Cs(CS_ARCH_ARM64, CS_MODE_ARM); self.md.detail = True
        self.bodies, self.fingerprints = {}, {}
        try:
            ranges = fde_ranges(image)
        except (AssertionError, ValueError, IndexError, struct.error) as e:
            raise MatchError(f'cannot read function boundaries: {e}') from e
        self.functions = {}
        for start, end in ranges:
            if not 0 <= start < end <= min(text_end, len(image)) or start % 4 or end % 4: continue
            if start in self.functions and self.functions[start] != end:
                raise MatchError(f'conflicting function boundaries at {start:#x}')
            self.functions[start] = end
        self.imports = None
        self._text = None

    @property
    def text(self):
        """Lazily cached read-only uint32 view of the module's executable text words."""
        view = getattr(self, '_text', None)
        if view is None:
            view = memoryview(bytes(self.image[:min(self.text_end, len(self.image)) // 4 * 4])).cast('I')
            self._text = view
        return view

    def _body(self, start):
        if start in self.bodies: return self.bodies[start]
        end = self.functions[start]
        code = self.image[start:end]
        words = list(struct.unpack('<' + 'I' * (len(code) // 4), code))
        # Decoded as brk so that the rest of the function can be read; the digest below still covers the word itself
        decode = struct.pack('<' + 'I' * len(words), *(BRK if w == TRAP_WORD else w for w in words))
        ins = list(self.md.disasm(decode, start))
        if len(ins) * 4 != len(code): raise MatchError(f'undecodable function at {start:#x}')
        normalized, branches = words.copy(), []
        for i, (w, op) in enumerate(zip(words, ins)):
            branch = _relative(w)
            if branch:
                mask, delta = branch; target = op.address + delta
                if not start <= target < end:
                    normalized[i] &= ~mask
                    branches.append((i * 4, target))
            elif w & 0x1f000000 == 0x10000000:  # ADR / ADRP
                delta = _signed(((w >> 29) & 3) | ((w >> 5) & 0x7ffff) << 2, 21)
                if w & 0x80000000 or not start <= op.address + delta < end:
                    normalized[i] &= 0x9f00001f
            elif w & 0x3b000000 == 0x18000000:  # literal load
                target = op.address + _signed((w >> 5) & 0x7ffff, 19) * 4
                if not start <= target < end: normalized[i] &= 0xff00001f
            if w & 0x9f000000 != 0x90000000: continue
            rd = w & 31
            for j in range(i + 1, min(i + 9, len(words))):
                u = words[j]
                # The low part of an ADRP address, not an ordinary member offset.
                if ((u & 0xffc00000 == 0x91000000 or u & 0x3b000000 == 0x39000000)
                        and (u >> 5) & 31 == rd):
                    normalized[j] &= ~0x3ffc00
                    break
                if _relative(u) or ins[j].mnemonic in ('br', 'blr', 'ret'): break
                _, writes = ins[j].regs_access()
                if any(ins[j].reg_name(r) in (f'x{rd}', f'w{rd}', {29: 'fp', 30: 'lr'}.get(rd, '')) for r in writes): break
        digest = hashlib.sha256(struct.pack('<' + 'I' * len(normalized), *normalized)).hexdigest()
        self.bodies[start] = digest, branches
        return digest, branches

    def _import_slots(self):
        """GOT slot -> symbol name from DT_JMPREL; unknown formats cannot match."""
        if self.imports is not None: return self.imports
        self.imports = {}
        img = self.image
        try:
            mod = struct.unpack_from('<I', img, 4)[0]
            dyn = mod + struct.unpack_from('<i', img, mod + 4)[0]
            tags = {}
            for pos in range(dyn, min(len(img) - 15, dyn + 4096 * 16), 16):
                tag, value = struct.unpack_from('<qQ', img, pos)
                if tag == 0: break
                tags[tag] = value
            if tags.get(20) != 7: return self.imports  # DT_PLTREL must be DT_RELA
            for pos in range(tags[23], tags[23] + tags[2], 24):
                slot, info, _ = struct.unpack_from('<QQq', img, pos)
                if info & 0xffffffff != 1026: continue  # R_AARCH64_JUMP_SLOT
                name = struct.unpack_from('<I', img, tags[6] + (info >> 32) * 24)[0] + tags[5]
                self.imports[slot] = bytes(img[name:img.index(0, name)]).decode('utf-8')
        except (KeyError, ValueError, IndexError, struct.error):
            self.imports = {}
        return self.imports

    def _plt_import(self, target):
        """The imported symbol whose PLT entry is at target, else None. AArch64 PLT: adrp x16, page; ldr x17,[x16,#lo]; add x16,x16,#lo; br x17"""
        if 0 <= target <= min(self.text_end, len(self.image)) - 16:
            a, b, c, d = struct.unpack_from('<4I', self.image, target)
            if (a & 0x9f00001f == 0x90000010 and b & 0xffc003ff == 0xf9400211
                    and c & 0xffc003ff == 0x91000210 and d == 0xd61f0220):
                page = (target & ~0xfff) + (_signed(((a >> 29) & 3) | ((a >> 5) & 0x7ffff) << 2, 21) << 12)
                lo = ((b >> 10) & 0xfff) * 8
                if (c >> 10) & 0xfff == lo: return self._import_slots().get(page + lo)
        return None

    def callers(self, name):
        """{function start: [offsets in it of each bl to the imported symbol name]}: the complete unwind functions that call it directly"""
        out, plt = {}, {}
        words = self.text
        for start, end in self.functions.items():
            for i in range(start // 4, end // 4):
                w = words[i]
                if w & 0xfc000000 != 0x94000000: continue
                target = 4 * i + _signed(w & 0x3ffffff, 26) * 4
                if target not in plt: plt[target] = self._plt_import(target) == name
                if plt[target]: out.setdefault(start, []).append(4 * i - start)
        return out

    def _callee(self, target):
        if 0 <= target <= min(self.text_end, len(self.image)) - 16:
            a, b = struct.unpack_from('<2I', self.image, target)
            name = self._plt_import(target)
            if name: return ('import', name)
            # The SDK's system call wrappers are assembly without unwind entries; `svc #n; ret` is identified by its call number
            if a & 0xffe0001f == 0xd4000001 and b == 0xd65f03c0 and target not in self.functions: return ('svc', (a >> 5) & 0xffff)
        if target not in self.functions: raise MatchError(f'callee has no verified boundary or import at {target:#x}')
        return ('function', self.functions[target] - target, self._body(target)[0])

    def fingerprint(self, start):
        if start not in self.fingerprints:
            body, branches = self._body(start)
            refs = [(off, self._callee(target)) for off, target in branches]
            self.fingerprints[start] = hashlib.sha256(json.dumps([body, refs], separators=(',', ':')).encode()).hexdigest()
        return self.fingerprints[start]

    def recipe(self, offset, old, new, name) -> dict:
        """Prepare a rule from a reviewed cut; the caller must validate another build."""
        starts = [s for s, e in self.functions.items() if s <= offset and offset + len(bytes.fromhex(old)) <= e]
        if len(starts) != 1: raise MatchError('cut must belong to exactly one complete unwind function')
        start, = starts
        rule = dict(name=name, size=self.functions[start] - start, fingerprints=[self.fingerprint(start)],
                    cuts=[(offset - start, old, new, name)])
        validate(rule)
        if self.image[offset:offset + len(bytes.fromhex(old))] != bytes.fromhex(old): raise MatchError('original bytes do not match')
        self.match(rule)  # an authoring tool must reject an ambiguous reference too
        return rule

    def patch_recipe(self, cuts, name) -> dict:
        """One rule from several reviewed cuts that must apply together (a constant spread over several functions); the caller must validate another build"""
        functions = {}
        for offset, old, new, reason in cuts:
            starts = [s for s, e in self.functions.items() if s <= offset and offset + len(bytes.fromhex(old)) <= e]
            if len(starts) != 1: raise MatchError(f'cut at {offset:#x} must belong to exactly one complete unwind function')
            if self.image[offset:offset + len(bytes.fromhex(old))] != bytes.fromhex(old): raise MatchError(f'original bytes do not match at {offset:#x}')
            functions.setdefault(starts[0], []).append((offset - starts[0], old, new, reason))
        fns = [dict(size=self.functions[s] - s, fingerprints=[self.fingerprint(s)], cuts=c) for s, c in sorted(functions.items())]
        rule = dict(name=name, **fns[0]) if len(fns) == 1 else dict(name=name, functions=fns)
        validate(rule)
        self.match_patch(rule)
        return rule

    def locate(self, size, fingerprints):
        """The start of the one function of this size with one of these fingerprints; MatchError unless exactly one matches"""
        matches = []
        for start, end in self.functions.items():
            if end - start != size: continue
            try: digest = self.fingerprint(start)
            except MatchError: continue
            if digest in fingerprints: matches.append(start)
        if len(matches) != 1: raise MatchError(f'{len(matches)} matching functions (need exactly one)')
        return matches[0]

    def locate_rule(self, rule):
        """The start of a rule's function, directly by fingerprint or through its unique called_by direct call."""
        caller = rule.get('called_by')
        if caller is None:
            return self.locate(rule['size'], rule['fingerprints'])
        site = self.locate(caller['size'], caller['fingerprints']) + caller['call']
        word, = struct.unpack_from('<I', self.image, site)
        if word & 0xfc000000 != 0x94000000:
            raise MatchError(f'expected a direct call at {site:#x}')
        start = site + 4 * _signed(word & 0x3ffffff, 26)
        if (self.functions.get(start) != start + rule['size']
                or self.fingerprint(start) not in rule['fingerprints']):
            raise MatchError(f'callee at {start:#x} does not match')
        return start

    def _apply_cuts(self, start, raw_cuts, *, fps_60=False, check_interior=False):
        targets = (Function(self, start, []).branch_targets()
                   if (fps_60 or check_interior) and any(len(bytes.fromhex(old)) > 4 for _, old, _, _ in raw_cuts) else set())
        cuts = []
        for delta, old, new, reason in raw_cuts:
            off = start + delta
            ob = bytes.fromhex(old)
            if targets & set(range(off + 4, off + len(ob), 4)):
                raise MatchError(f'branch targets interior of {"fps_60 " if fps_60 else ""}cut at {off:#x}')
            if self.image[off:off + len(ob)] != ob: raise MatchError(f'original bytes differ at {off:#x}')
            cuts.append((off, old, new, reason + ' [function match]'))
        return cuts

    def match(self, rule, *, fps_60=False):
        fps_60 = fps_60 or bool(rule.get('fps_60'))
        validate(rule, position_independent=fps_60)
        if 'locate' in rule:
            res = rule['locate'](self)
            if isinstance(res, tuple) and len(res) == 2:
                entries = [res]
            elif isinstance(res, list) and res and all(isinstance(e, tuple) and len(e) == 2 for e in res):
                entries = res
            else:
                raise MatchError('image-anchored cut rule must return (start, cuts) or [(start, cuts), ...]')
            cuts, starts = [], set()
            for start, raw_cuts in entries:
                if not isinstance(start, int) or start not in self.functions:
                    raise MatchError(f'located start {start!r} is not a verified unwind function')
                if start in starts:
                    raise MatchError(f'located function {start:#x} matched more than once')
                starts.add(start)
                try:
                    _validate_cuts(raw_cuts, self.functions[start] - start, position_independent=fps_60)
                except ValueError as e:
                    raise MatchError(str(e)) from e
                cuts.extend(self._apply_cuts(start, raw_cuts, fps_60=fps_60, check_interior=True))
            return cuts
        elif 'calls' in rule:
            start, calls = _locate_callers(self, rule['calls'])
            fn = Function(self, start, calls)
            raw_cuts = rule['find'](fn)
            try:
                _validate_cuts(raw_cuts, fn.end - fn.start, position_independent=fps_60)
            except ValueError as e:
                raise MatchError(str(e)) from e
        else:
            start = self.locate_rule(rule)
            if 'check' in rule:
                rule['check'](self, start)
            raw_cuts = rule['cuts']
        return self._apply_cuts(start, raw_cuts, fps_60=fps_60, check_interior='calls' in rule)

    def match_patch(self, rule):
        """The cuts of a rule of one or several functions: every function must match exactly once, at distinct places, or there are none.
        A miss names every function that did not match (the ones a port to the build must review)"""
        validate(rule)
        fps_60 = bool(rule.get('fps_60'))
        if 'functions' not in rule: return self.match(rule, fps_60=fps_60)
        cuts, starts, misses, n = [], set(), [], len(rule['functions'])
        for i, fn in enumerate(rule['functions'], 1):
            try: got = self.match(dict(fn, name=rule['name']), fps_60=fps_60)
            except MatchError as e:
                misses.append(f'function {i} of {n} ({fn["size"]} bytes): {e}'); continue
            start = got[0][0] - fn['cuts'][0][0]
            if start in starts: misses.append(f'function {i} of {n} matched a function another one did')
            starts.add(start); cuts += got
        if misses: raise MatchError('; '.join(misses) + (f'; the other {n - len(misses)} matched' if len(misses) < n else ''))
        return cuts


def _call_symbols(calls):
    if isinstance(calls, str):
        return (calls,) if calls else None
    if not isinstance(calls, (list, tuple)) or not calls:
        return None
    syms = tuple(s for s in calls if isinstance(s, str) and s)
    if len(syms) != len(calls) or len(set(syms)) != len(syms):
        return None
    return syms


def _calls_label(calls):
    syms = _call_symbols(calls)
    if syms is None:
        raise ValueError('invalid calls anchor')
    return syms[0] if len(syms) == 1 else ' and '.join(syms)


def _locate_callers(module, calls):
    syms = _call_symbols(calls)
    if syms is None:
        raise ValueError('invalid calls anchor')
    found = module.callers(syms[0])
    for sym in syms[1:]:
        other = module.callers(sym)
        found = {s: cs for s, cs in found.items() if s in other}
    if len(found) != 1:
        raise MatchError(f'{len(found)} functions call {_calls_label(calls)} (need exactly one)')
    (start, offsets), = found.items()
    return start, offsets


def validate_function(rule):
    """The function part of a rule: a name, its size and its fingerprints"""
    if not rule['name'] or not isinstance(rule['size'], int) or rule['size'] <= 0 or rule['size'] % 4: raise ValueError('invalid function size/name')
    if not isinstance(rule['fingerprints'], (list, tuple)) or not rule['fingerprints']: raise ValueError('missing function fingerprints')
    for digest in rule['fingerprints']:
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest): raise ValueError('invalid function fingerprint')


def validate_called_by(caller, name):
    """A rule's optional called_by locator: unique caller size, fingerprints and direct-call offset."""
    if not isinstance(caller, dict) or set(caller) != {'size', 'fingerprints', 'call'}:
        raise ValueError('called_by needs the caller size, fingerprints and call offset')
    validate_function(dict(caller, name=name))
    call = caller['call']
    if not isinstance(call, int) or call % 4 or not 0 <= call < caller['size']:
        raise ValueError('invalid function-relative call')


def validate_stub(rule):
    """Validate the anchor, emitter and optional discovery callback for MATCH_FRAME_STEP or MATCH_STUBS.

    A finder checks the patch's dependencies together and returns its operands and any
    named companion functions. Without a finder, each optional companion has its own fingerprint.
    An image-anchored rule uses locate(module) when the target function has no unwind entry.
    reviewed records finder/locator results for the binding inventory and profile tests.
    """
    if 'locate' in rule:
        required = {'name', 'locate', 'stub', 'reviewed'}
        if not required <= rule.keys() <= required | {'others', 'anchor', 'scratch'}:
            raise ValueError('an image-anchored stub rule needs name, locate, stub and reviewed (and may name anchor, others or scratch)')
        if not isinstance(rule['reviewed'], (list, tuple)) or not rule['reviewed']:
            raise ValueError('an image-anchored stub rule lists what locate returned on the reviewed builds')
        if not rule['name']: raise ValueError('an image-anchored stub rule needs a name')
        if not callable(rule['locate']) or not callable(rule['stub']):
            raise ValueError('an image-anchored stub rule\'s locate and stub must be functions')
        if 'anchor' in rule and (not isinstance(rule['anchor'], str) or not rule['anchor']):
            raise ValueError('an image-anchored stub rule anchor must be a non-empty string')
        if 'scratch' in rule and (isinstance(rule['scratch'], bool) or not isinstance(rule['scratch'], int) or not 0 < rule['scratch'] <= 0x3f00):
            raise ValueError('an image-anchored stub rule scratch must be an integer in 1..0x3f00')
        if 'others' in rule:
            labels = rule['others']
            if (not isinstance(labels, (list, tuple)) or not labels or len(set(labels)) != len(labels)
                    or any(not isinstance(label, str) or not label for label in labels)):
                raise ValueError('an image-anchored stub rule\'s others must be distinct non-empty labels')
        return
    if 'calls' in rule or 'find' in rule:
        required = {'name', 'find', 'stub', 'reviewed'}
        if 'calls' in rule:
            required.add('calls')
            if _call_symbols(rule['calls']) is None:
                raise ValueError('an anchored frame-step rule names the imported symbol it calls')
        else:
            required.update(('size', 'fingerprints'))
        if not required <= rule.keys() <= required | {'others'}:
            raise ValueError(f'an anchored frame-step rule needs {", ".join(sorted(required))} (and may name others)')
        if 'calls' not in rule:
            validate_function(rule)
        if not isinstance(rule['reviewed'], (list, tuple)) or not rule['reviewed']: raise ValueError('an anchored frame-step rule lists what find returned on the reviewed builds')
        if not rule['name']: raise ValueError('an anchored frame-step rule needs a name')
        if not callable(rule['find']) or not callable(rule['stub']): raise ValueError('an anchored frame-step rule\'s find and stub must be functions')
        if 'others' in rule:
            labels = rule['others']
            if (not isinstance(labels, (list, tuple)) or not labels or len(set(labels)) != len(labels)
                    or any(not isinstance(label, str) or not label for label in labels)):
                raise ValueError('an anchored frame-step rule\'s others must be distinct non-empty labels')
        return
    if not {'name', 'size', 'fingerprints', 'stub'} <= set(rule) <= {'name', 'size', 'fingerprints', 'stub', 'others', 'called_by'}:
        raise ValueError('a frame-step rule needs name, size, fingerprints and stub (and may name others or called_by)')
    validate_function(rule)
    if 'called_by' in rule:
        validate_called_by(rule['called_by'], rule['name'])
    if not callable(rule['stub']): raise ValueError('a frame-step rule\'s stub must be a function of the context')
    if not isinstance(rule.get('others', {}), dict): raise ValueError('a frame-step rule\'s others are {label: {size, fingerprints}}')
    for label, fn in rule.get('others', {}).items():
        if not isinstance(fn, dict) or set(fn) != {'size', 'fingerprints'}: raise ValueError(f'another function of a frame-step rule ({label}) needs size and fingerprints')
        validate_function(dict(fn, name=label))


def _locate_stub_rule(module, rule):
    """Locate the anchor and run its finder, if present, before the stub can write."""
    if 'locate' in rule:
        res = rule['locate'](module)
        if 'others' in rule:
            if not isinstance(res, tuple) or len(res) != 3 or not isinstance(res[2], dict):
                raise MatchError('image-anchored rule with others must return (start, found, {label: start})')
            start, got, others = res
        else:
            if not isinstance(res, tuple) or len(res) != 2:
                raise MatchError('image-anchored rule must return (start, found)')
            start, got, others = res[0], res[1], {}
        if not isinstance(start, int) or start % 4 or not 0 <= start < module.text_end:
            raise MatchError(f'located start {start!r} is outside text')
        if 'others' in rule:
            want = list(rule['others'])
            if set(others) != set(want):
                raise MatchError(f'anchored others mismatch: got {sorted(others)}, need {sorted(want)}')
            for label in want:
                fn_start = others[label]
                if not isinstance(fn_start, int) or fn_start % 4 or not 0 <= fn_start < module.text_end:
                    raise MatchError(f'{label}: {fn_start!r} is outside text')
            return start, {label: others[label] for label in want}, got
        return start, {}, got
    if 'calls' in rule:
        start, calls = _locate_callers(module, rule['calls'])
    else:
        start, calls = module.locate_rule(rule), []
    if 'find' not in rule:
        return start, None, None
    res = rule['find'](Function(module, start, calls))
    if 'others' not in rule:
        return start, {}, res
    if not isinstance(res, tuple) or len(res) != 2 or not isinstance(res[1], dict):
        raise MatchError('anchored rule with others must return (found, {label: start})')
    got, others = res
    want = list(rule['others'])
    if set(others) != set(want):
        raise MatchError(f'anchored others mismatch: got {sorted(others)}, need {sorted(want)}')
    for label in want:
        fn_start = others[label]
        if not isinstance(fn_start, int) or fn_start not in module.functions:
            raise MatchError(f'{label}: {fn_start!r} is not a verified unwind function')
    return start, {label: others[label] for label in want}, got


def _as_image(image, text_end):
    return image if isinstance(image, Image) else Image(image, text_end)


def locate_stub(image, text_end, rules, report=print):
    """(rule, function start, others, found) of the one frame-step rule that matches, or None with a red line. Rules are one patch's reviewed implementations (one name): exactly one
    must match. others maps each of the rule's other functions to its start, or to None with a red line when not exactly one matches: the stub leaves that part out, the rest still
    goes in. found is what the rule's find returned, if it has one."""
    if not rules: return None
    for rule in rules: validate_stub(rule)
    names = {rule['name'] for rule in rules}
    if len(names) != 1: raise ValueError(f'a module has one frame step: rules named {sorted(names)}')
    name, = names
    try: module = _as_image(image, text_end)
    except MatchError as e:
        report(f'[RED] frame step {name!r} skipped: {e}'); return None
    found, misses = [], []
    for i, rule in enumerate(rules, 1):
        try:
            found.append((i, rule, *_locate_stub_rule(module, rule)))
        except MatchError as e: misses.append(str(e))
    if len(found) != 1:
        report(f'[RED] frame step {name!r} skipped: ' + (f'{len(found)} implementations match (need exactly one)' if found else '; '.join(misses)))
        return None
    (i, rule, start, others, got), = found
    how = f' (the one that calls {_calls_label(rule["calls"])})' if 'calls' in rule else f' ({rule["anchor"]})' if 'anchor' in rule else ''
    report(f'frame step {name!r}: matched the function at {start:#x}{how}'
           + (f' (implementation {i} of {len(rules)})' if len(rules) > 1 else ''))
    if others is not None:
        for label, at in others.items(): report(f'frame step {name!r}: {label} at {at:#x}')
        return rule, start, others, got
    others = {}
    for label, fn in rule.get('others', {}).items():
        try:
            others[label] = module.locate(fn['size'], fn['fingerprints']); report(f'frame step {name!r}: {label} at {others[label]:#x}')
        except MatchError as e:
            others[label] = None; report(f'[RED] frame step {name!r}: {label} left out: {e}')
    return rule, start, others, got


def locate_stubs(image, text_end, rules, report=print, red=True):
    """Locate every matching named stub group in rules (engine-wide MATCH_STUBS). Returns [(rule, start, others, found), ...].
    Rules with the same name are alternatives for one patch (exactly one must match); different names are independent patches.
    red=False logs a group that does not match as a plain line (engine-wide patches, which most games do not need)."""
    if not rules: return []
    groups = {}
    for rule in rules:
        validate_stub(rule)
        groups.setdefault(rule['name'], []).append(rule)
    try: module = _as_image(image, text_end)
    except MatchError as e:
        for name in groups: report(f'{"[RED] " if red else ""}stub {name!r} skipped: {e}')
        return []
    out = []
    for name, alternatives in groups.items():
        found, misses = [], []
        for i, rule in enumerate(alternatives, 1):
            try:
                found.append((i, rule, *_locate_stub_rule(module, rule)))
            except MatchError as e: misses.append(str(e))
        if len(found) != 1:
            report(f'{"[RED] " if red else ""}stub {name!r} skipped: ' + (f'{len(found)} implementations match (need exactly one)' if found else '; '.join(misses)))
            continue
        (i, rule, start, others, got), = found
        how = f' (the one that calls {_calls_label(rule["calls"])})' if 'calls' in rule else f' ({rule["anchor"]})' if 'anchor' in rule else ''
        report(f'stub {name!r}: matched the function at {start:#x}{how}'
               + (f' (implementation {i} of {len(alternatives)})' if len(alternatives) > 1 else ''))
        if others is not None:
            for label, at in others.items(): report(f'stub {name!r}: {label} at {at:#x}')
            out.append((rule, start, others, got))
            continue
        others = {}
        for label, fn in rule.get('others', {}).items():
            try:
                others[label] = module.locate(fn['size'], fn['fingerprints']); report(f'stub {name!r}: {label} at {others[label]:#x}')
            except MatchError as e:
                others[label] = None; report(f'[RED] stub {name!r}: {label} left out: {e}')
        out.append((rule, start, others, got))
    return out


class Function:
    """A function an anchored frame-step rule located, for its find(): start and end (module offsets), calls (offsets in it of its calls to the anchor), words (its
    instruction words) and the module's text words (text), with checks that read the code (uses, branch_targets). They raise MatchError on code they cannot read"""
    def __init__(self, module, start, calls):
        self.module, self.start, self.end, self.calls = module, start, module.functions[start], calls
        self.words = list(struct.unpack_from('<' + 'I' * ((self.end - start) // 4), module.image, start))

    @property
    def text(self):
        """Read-only uint32 view of the module's text words, shared via Image when available."""
        view = getattr(self.module, 'text', None)
        if view is not None:
            return view
        view = getattr(self, '_text', None)
        if view is None:
            view = memoryview(bytes(self.module.image[:min(self.module.text_end, len(self.module.image)) // 4 * 4])).cast('I')
            self._text = view
        return view

    def _decoded(self):
        code = struct.pack('<' + 'I' * len(self.words), *(BRK if w == TRAP_WORD else w for w in self.words))
        ins = list(self.module.md.disasm(code, self.start))
        if len(ins) != len(self.words): raise MatchError(f'undecodable function at {self.start:#x}')
        return ins

    def uses(self, regs):
        """The registers of regs (x16, v16, ...: w and x name one, b / h / s / d / q / v one) any instruction of the function reads or writes"""
        def base(r): return 'x' + r[1:] if r[0] == 'w' and r[1:].isdigit() else 'v' + r[1:] if r[0] in 'bhsdqv' and r[1:].isdigit() else r
        got = set()
        for op in self._decoded():
            try: read, written = op.regs_access()
            except Exception as e: raise MatchError(f'cannot read the registers of {op.mnemonic} at {op.address:#x}: {e}') from e
            got |= {base(op.reg_name(r)) for r in (*read, *written)} & set(regs)
        return got

    def branch_targets(self):
        """The module offsets inside the function that a direct branch in it goes to"""
        out = set()
        for i, w in enumerate(self.words):
            branch = _relative(w)
            if branch and self.start <= self.start + 4 * i + branch[1] < self.end: out.add(self.start + 4 * i + branch[1])
        return out


def _validate_cuts(cuts, size, *, position_independent=False):
    """Validate function-relative cuts against size and PC-relative replacement rules."""
    if not isinstance(cuts, (list, tuple)) or not cuts:
        raise ValueError('function patch has no cuts')
    used = set()
    for item in cuts:
        if not isinstance(item, (list, tuple)) or len(item) != 4:
            raise ValueError('invalid function-relative cut')
        delta, old, new, reason = item
        if not isinstance(delta, int) or not isinstance(old, str) or not isinstance(new, str) or not isinstance(reason, str):
            raise ValueError('invalid function-relative cut')
        ob, nb = bytes.fromhex(old), bytes.fromhex(new)
        # Runtime-selectable cuts run both sequences in a trampoline. Only in-place cuts need equal lengths.
        if (not reason or not ob or not nb or len(ob) % 4 or len(nb) % 4 or delta % 4
                or (not position_independent and len(ob) != len(nb))
                or not 0 <= delta <= size - len(ob)): raise ValueError('invalid function-relative cut')
        span = set(range(delta, delta + len(ob)))
        if used & span: raise ValueError('overlapping cuts')
        used |= span
        if position_independent:
            for side, raw in (('original', ob), ('replacement', nb)):
                for (w,) in struct.iter_unpack('<I', raw):
                    if _pc_relative(w):
                        raise ValueError(f'fps_60 {side} must not contain PC-relative instructions')
        else:
            for i, (w,) in enumerate(struct.iter_unpack('<I', nb)):
                # The fingerprint keeps a function's internal branches exact, so a branch that stays inside it means the same on every build that matches. Anything else depends on an address
                branch = _relative(w)
                if _pc_relative(w) and not (branch and 0 <= delta + i * 4 + branch[1] < size):
                    raise ValueError('replacement must not contain PC-relative instructions, except branches inside the matched function')


def validate(rule, *, position_independent=False):
    """Reject malformed rules and replacements whose meaning depends on an address."""
    if 'alias_only' in rule and not isinstance(rule['alias_only'], bool):
        raise ValueError('alias_only must be a bool')
    if 'fps_60' in rule and not isinstance(rule['fps_60'], bool):
        raise ValueError('fps_60 must be a bool')
    if rule.get('alias_only') and rule.get('fps_60'):
        raise ValueError('alias_only and fps_60 cannot both be set')
    position_independent = position_independent or bool(rule.get('fps_60'))
    if 'functions' in rule:
        if not {'name', 'functions'} <= set(rule) <= {'name', 'functions', 'alias_only', 'fps_60'}:
            raise ValueError('a patch of several functions needs only name, functions and optional alias_only or fps_60')
        if not isinstance(rule['functions'], (list, tuple)) or len(rule['functions']) < 2: raise ValueError('a patch of several functions needs at least two')
        for fn in rule['functions']:
            if {'name', 'functions', 'alias_only', 'fps_60', 'calls', 'find', 'locate'} & set(fn):
                raise ValueError('a function of a patch has size, fingerprints, cuts and optional called_by and check')
            validate(dict(fn, name=rule['name']), position_independent=position_independent)
        return
    if 'locate' in rule:
        required = {'name', 'locate'}
        if not required <= set(rule) <= required | {'alias_only', 'fps_60'}:
            raise ValueError('an image-anchored function patch needs name and locate (and optional alias_only or fps_60)')
        if not isinstance(rule['name'], str) or not rule['name']:
            raise ValueError('invalid function size/name')
        if not callable(rule['locate']):
            raise ValueError('an image-anchored function patch locate must be callable')
        return
    if 'calls' in rule or 'find' in rule:
        required = {'name', 'calls', 'find'}
        if not required <= set(rule) <= required | {'alias_only', 'fps_60'}:
            raise ValueError('an anchored function patch needs name, calls and find (and optional alias_only or fps_60)')
        if not isinstance(rule['name'], str) or not rule['name']:
            raise ValueError('invalid function size/name')
        if _call_symbols(rule['calls']) is None:
            raise ValueError('an anchored function patch names the imported symbol it calls')
        if not callable(rule['find']):
            raise ValueError('an anchored function patch find must be callable')
        return
    required = {'name', 'size', 'fingerprints', 'cuts'}
    if not required <= set(rule) <= required | {'called_by', 'alias_only', 'fps_60', 'check'}:
        raise ValueError('function patch needs name, size, fingerprints and cuts')
    validate_function(rule)
    if 'called_by' in rule:
        validate_called_by(rule['called_by'], rule['name'])
    if 'check' in rule and not callable(rule['check']):
        raise ValueError('a function patch check must be callable')
    _validate_cuts(rule['cuts'], rule['size'], position_independent=position_independent)


def resolve(image, text_end, rules, report=print, outcomes=None, red=True, alias_only=None, fps_60=None):
    """Return verified cuts without mutating the image; refuse missing/ambiguous rules. outcomes, a list, gets (patch name, cut offsets or None, why) for each patch.
    red=False logs a patch that does not apply as a plain line (SDK-wide patches, which a module may not need). alias_only and fps_60, sets, receive the offsets of matched rules with alias_only=True or fps_60=True."""
    if not rules: return []
    groups = {}
    # Rules with the same name are one patch's reviewed implementations (code another build changed, with its own size or cut offsets): exactly one of them must match
    for rule in rules: groups.setdefault(rule['name'], []).append(rule)
    def missed(name, why):
        report(f'{"[RED] " if red else ""}function patch {name!r} skipped: {why}')
        if outcomes is not None: outcomes.append((name, None, why))
    try: module = _as_image(image, text_end)
    except MatchError as e:
        for name in groups: missed(name, str(e))
        return []
    cuts = []
    for name, alternatives in groups.items():
        found, misses = [], []
        for i, rule in enumerate(alternatives, 1):
            try: found.append((i, rule, module.match_patch(rule)))
            except MatchError as e: misses.append(str(e))
        if len(found) != 1:
            missed(name, f'{len(found)} implementations match (need exactly one)' if found else '; '.join(misses))
            continue
        (i, matched_rule, got), = found
        cuts.extend(got)
        if alias_only is not None and matched_rule.get('alias_only'): alias_only.update(c[0] for c in got)
        if fps_60 is not None and matched_rule.get('fps_60'): fps_60.update(c[0] for c in got)
        report(f'function patch {name!r}: matched at {", ".join(f"{c[0]:#x}" for c in got)}' + (f' (implementation {i} of {len(alternatives)})' if len(alternatives) > 1 else ''))
        if outcomes is not None: outcomes.append((name, [c[0] for c in got], f'implementation {i} of {len(alternatives)}'))
    occupied = set()
    for off, old, _, _ in cuts:
        span = set(range(off, off + len(bytes.fromhex(old))))
        if span & occupied: raise MatchError('function patches overlap')
        occupied |= span
    return cuts


def registered_cuts(build_id):
    """The CUTS the patch files register for a build ID (dm/tools/sdk_patches.py, dm/games/*/patches.py), or None"""
    import glob, os, runpy
    here = os.path.dirname(os.path.abspath(__file__))
    for path in [os.path.join(here, 'sdk_patches.py')] + sorted(glob.glob(os.path.join(glob.escape(here), '../games/*/patches.py'))):   # escaped: brackets in a parent folder are a glob pattern
        cuts = runpy.run_path(path).get('CUTS', {})
        if build_id in cuts: return cuts[build_id]
    return None


if __name__ == '__main__':
    import argparse, os
    from nso_syms import load
    ap = argparse.ArgumentParser(description='Prepare an opt-in function patch from a reviewed NSO cut, or from all of a registered build\'s cuts as one patch (--registered); '
                                 'verify its match on another build before registering it.')
    ap.add_argument('nso'); ap.add_argument('cut', nargs='*', metavar='offset old new name', help='one reviewed cut')
    ap.add_argument('--registered', metavar='NAME', help='every cut the patch files register for this NSO\'s build ID, as one patch NAME that applies whole or not at all')
    args = ap.parse_args()
    with open(args.nso, 'rb') as f: header = f.read(0x50)
    module = Image(load(args.nso), struct.unpack_from('<I', header, 0x18)[0])
    if args.registered:
        if args.cut: ap.error('--registered takes no cut')
        bid = header[0x40:0x50].hex()
        cuts = registered_cuts(bid)
        if not cuts: ap.error(f'no CUTS registered for build {bid}')
        where = f'{os.path.basename(args.nso)} {bid[:8]}'
        rule = module.patch_recipe([(off, old, new, f'{why} (as {where} +{off:#x})') for off, old, new, why in cuts], args.registered)
    else:
        if len(args.cut) != 4: ap.error('give offset, old, new and name, or --registered NAME')
        rule = module.recipe(int(args.cut[0], 0), args.cut[1], args.cut[2], args.cut[3])
    print(json.dumps(rule, indent=2))
