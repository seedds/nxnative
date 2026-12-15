#!/usr/bin/env python3
# cb_extent.py <dmsh_b version dir> <output tsv>: how far into each uniform slot (cbuf binding) a shader can read, from the translated MSL. A line lists, per shader key, the slots whose
# reads are all proven to stay inside the first <bytes> bytes: `<key>\t<reg>:<bytes> ...` (reg as in the reflection json, bytes a multiple of 16). A slot left out may be read anywhere in its
# binding. Indices are bounded with c1_guard.py's interval arithmetic; any other use of the binding's name (a pointer handed on, a member other than _m0) leaves the slot out.
# `s<reg>` marks a storage slot the shader never writes (unwritten); the host notes GPU writes for every other storage binding (nvn_mtl.m sbw_note).
# The host (nvn_mtl.m cb_ext) reads only that much of a binding when it has to copy one: a uniform block the game updates in part inside a render pass (ubp_get). Breath of the Wild binds
# a 64 KiB block to the vertex stage and updates its first 64 bytes 221 times a frame, while its vertex shaders read at most 544 bytes of it.
# The host loads the table only when its header names its library's chain version and inputs stamp (like c1_full.tsv); dmsh_build.py makes it after each full build
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from c1_guard import Definitions, Interval, known, memo_answer, memo_map, memo_reflection, outputs, read_bytes, text_of, write_table   # noqa: E402  (memo_map: DMSH_TABLE_MEMO, see c1_guard.py)
import dmsh_abi as abi   # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'tools'))
import shader_lib   # noqa: E402

MAX = 65536
DECLARED = re.compile(r"\s*\[\[id\(")


def word(c): return c.isalnum() or c == "_"   # \w


def uses_of(source, name):
    r"""(how often name stands in source as a word, how often of those as the argument buffer's member `name [[id(`): the counts of \bname\b and \bname\s*\[\[id\(, found with
    str.find. A pattern that starts with \b is tried at every character, and each of a shader's bindings took two such scans: nearly half of this tool's time"""
    if not name or not word(name[0]) or not word(name[-1]):
        return len(re.findall(r"\b" + re.escape(name) + r"\b", source)), len(re.findall(r"\b" + re.escape(name) + r"\s*\[\[id\(", source))
    uses = declared = 0; i = source.find(name)
    while i >= 0:
        j = i + len(name)
        if not (i and word(source[i - 1])) and not (j < len(source) and word(source[j])):
            uses += 1; declared += bool(DECLARED.match(source, j))
        i = source.find(name, i + 1)
    return uses, declared


def extents(source, bindings):
    """{reg: bytes} for the cbuf bindings whose every read is a proven index into _m0"""
    out, definitions = {}, None
    for b in bindings:
        if b.get("kind") != abi.KIND_CBUF or "reg" not in b: continue
        name = b["msl_name"]
        uses, declared = uses_of(source, name)   # declared: the argument buffer member
        reads = re.findall(r"\(\*spvDescriptorSet0\." + re.escape(name) + r"\)\._m0\[([^\]]+)\]", source)
        if uses != len(reads) + declared: continue
        high = -1
        for index in set(reads):
            if definitions is None: definitions = Definitions(source)
            low, top = Interval(definitions).expression(index)
            if not known(low, top) or low < 0: high = None; break
            high = max(high, top)
        if high is None or 16 * (high + 1) >= MAX: continue
        out[b["reg"]] = 16 * (high + 1)
    return out


# Match only the translator's integer comparison followed immediately by its if block.
# Allow uninitialized temporaries between them, but no assignments or compound conditions.
GUARD = re.compile(
    r"^ *bool (_\d+) = (0 != )?as_type<int>\(dm_uword\(\(\*spvDescriptorSet0\.(\w+)\)\._m0\[(\d+)\], ([0-3])\)\)( == [1-9]\d*)?;\n"
    r"(?: *\w+ _\d+;\n)* *if \(\1\)\n *\{\n", re.M)
BRACE = re.compile(r'[{}]')


def zero_guards(source, bindings):
    """Map slots skipped when one selector word is zero to its slot and byte offset."""
    if 'dm_uword((*spvDescriptorSet0.' not in source or 'bool _' not in source: return {}
    buffers = [b for b in bindings if b.get('kind') == abi.KIND_CBUF and 'reg' in b]
    regs = {b['msl_name']: b['reg'] for b in buffers}
    if len(regs) < 2 or len(regs) != len(buffers) or len(set(regs.values())) != len(regs): return {}
    spans = {}
    for m in GUARD.finditer(source):
        _, ne, name, row, col, eq = m.groups()
        if bool(ne) == bool(eq) or name not in regs: continue
        off = int(row) * 16 + int(col) * 4
        if off >= 4096: continue   # maximum bytes in a uniform snapshot
        depth = 1
        for brace in BRACE.finditer(source, m.end()):
            depth += 1 if brace[0] == '{' else -1
            if not depth:
                if '#' in source[m.end():brace.start()]: return {}
                spans.setdefault((regs[name], off), []).append((m.end(), brace.start()))
                break
    if not spans or 'goto ' in source or '/*' in source or re.search(r'//.*[{}]|^ *#.*[{}]', source, re.M): return {}
    out = {}
    for name, reg in regs.items():
        uses, declared = uses_of(source, name)
        reads = [m.start() for m in re.finditer(r'\(\*spvDescriptorSet0\.' + re.escape(name) + r'\)\._m0\[', source)]
        if not reads or uses != declared + len(reads): continue
        for selector, ranges in spans.items():
            if reg != selector[0] and all(any(lo <= pos < hi for lo, hi in ranges) for pos in reads):
                out[reg] = selector
                break
    return out


WRITE = re.compile(r"\s*(?:=(?!=)|[-+*/%&|^]=|<<=|>>=|\+\+|--)")


def unwritten(source, bindings):
    """The storage slots (sbuf bindings) the shader never writes: every use of the name is (*<set>.<name>)._m0[...] read as a value. A use followed by an assignment, after
    an address-of (atomics take &...), or of any other form (the pointer handed to a function) counts as a write. SPIRV-Cross types every storage buffer Ryujinx emits as
    writable (device, not const device), so the host takes a binding as written unless the table lists it"""
    out = []
    for b in bindings:
        if b.get("kind") != abi.KIND_SBUF or "reg" not in b: continue
        name = "spvDescriptorSet0." + b["msl_name"]; ok = True
        for m in re.finditer(r"\(\*" + re.escape(name) + r"\b", source):
            j = m.end()
            if source[m.start() - 1:m.start()] == "&" or not source.startswith(")._m0[", j): ok = False; break
            j += len(")._m0"); depth = 0
            while j < len(source):   # the index and any further [..] or .member
                c = source[j]
                if c == "[": depth += 1
                elif c == "]": depth -= 1
                elif depth == 0 and not (c == "." or c.isalnum() or c == "_"): break
                j += 1
            if WRITE.match(source, j): ok = False; break
        if ok and len(re.findall(re.escape(name) + r"\b", source)) == len(re.findall(r"\(\*" + re.escape(name) + r"\b", source)):
            out.append(b["reg"])
    return sorted(set(out))


def tokens(reflection, metal):
    """Record read extents, read-only storage slots and guarded uniform reads."""
    if reflection is None: return ""
    try:
        bindings = json.loads(text_of(reflection)).get("bindings") or []
        if not any(b.get("kind") in (abi.KIND_CBUF, abi.KIND_SBUF) for b in bindings): return ""
        if metal is None: return ""
        source = text_of(metal)
    except ValueError:
        return ""
    guards = [f"g{r}={s}+{off}" for r, (s, off) in sorted(zero_guards(source, bindings).items())]
    return " ".join([f"{r}:{n}" for r, n in sorted(extents(source, bindings).items())] + [f"s{r}" for r in unwritten(source, bindings)] + guards)


def memo_row(path):   # (memo digest, answer, the table line or None) for one shader's reflection json: c1_guard.py memo_map's worker
    reflection, metal = read_bytes(path), read_bytes(path[:-5] + ".metal")
    digest, answer = memo_answer((memo_reflection(reflection), metal), lambda: tokens(reflection, metal) or "-")
    return digest, answer, os.path.basename(path)[:-len("_b.json")] + "\t" + answer if answer != "-" else None


def row(path):
    """The table line for one shader's reflection json, or None"""
    return memo_row(path)[2]


def main():
    if len(sys.argv) != 3:
        raise SystemExit(f"usage: {sys.argv[0]} <dmsh_b version dir> <output tsv>")
    lib, output = map(os.path.abspath, sys.argv[1:])
    version_dir = str(shader_lib.view(lib))   # its folder or its one file, read in place
    paths = [os.path.join(version_dir, n) for n in outputs(version_dir, "json") if n.endswith("_b.json")]
    rows = [r for r in memo_map("cb_extent", memo_row, paths) if r]
    slots, ro = sum(r.count(":") for r in rows), sum(len(re.findall(r"\bs\d+", r.split("\t", 1)[1])) for r in rows)
    write_table(lib, output, ["# cb-guards-v1  reg:bytes read extent, s<reg> read-only storage, g<reg>=<slot>+<offset> skipped for a zero selector (cb_extent.py)", *rows])
    print(f"bounded uniform reads: {slots} slots; storage slots never written: {ro}; {len(rows)} shaders")


if __name__ == "__main__":
    main()
