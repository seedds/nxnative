#!/usr/bin/env python3
# c1_guard.py <dmsh_b version dir> <output tsv>: lists the shaders whose reads of c1 (the shader's embedded constant segment) are not proven to stay inside the span the host's
# shared c1 banks give them. nvn_mtl.m c1_store packs the c1 of unlisted shaders into 4 MB banks: the data rounded up to 256 bytes, then a 256-byte zero gap, then the next shader's data.
# A listed shader gets an exclusive 64 KiB of zeros instead (reads past the data return 0, as on the Switch). The host loads the list only when its header names its library's chain version
# and inputs stamp (shader_lib.py table_head). dmsh_build.py runs it after each full build.
# An index is proven when interval arithmetic over the whole expression, following each variable's definition, gives 0 <= index and 16 * (index + 1) <= that span (_m0 is float4[4096]).
# Literals, & K, % K, >> K, min, max, clamp and casts bound a value; inputs, buffer reads and anything not understood are unbounded. Every stage's c1 counts (vp_, fp_, cp_, gp_ ...).
# The first version followed only the last variable of an index and took any mask, min or clamp it met as proof: `_1 + (_2 & 3u)` with _1 read from an input passed,
# masks wider than the data passed, and compute shaders (cp_c1) were never checked.
import hashlib
import json
import multiprocessing
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'tools'))
import romfs   # noqa: E402
import shader_lib   # noqa: E402


ACCESS = re.compile(r"\b[a-z]+_c1\)\._m0\[([^\]]+)\]")
DEFINITION = re.compile(r"\b(u?int|u?short|u?long|u?char|bool)\s+(_\d+)\s*=\s*([^;]+);")
ASSIGNMENT = re.compile(r"(?<![\w.])(_\d+)\s*(?:<<|>>|[-+*/%&|^])?=(?!=)|(?<![\w.])(_\d+)\s*(?:\+\+|--)|(?:\+\+|--)\s*(_\d+)\b")
ASSIGNED = re.compile(r"(_(?<![\w.]_)\d+)\s*(?:<<|>>|[-+*/%&|^])?=(?!=)")   # ASSIGNMENT's first form, its literal first (the scan stops only at a `_`): all ASSIGNMENT can match in a text without ++ and --
TOKEN = re.compile(r"\s*(0[xX][0-9a-fA-F]+[uU]?|\d+\.\d*(?:[eE][-+]?\d+)?f?|\d+[uU]?|[A-Za-z_]\w*(?:\.\w+)*|\.\w+|<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^~!?:(),<>\[\]])")
UNBOUNDED = (None, None)
_UNBOUNDED = (None, None, None)
TYPE_RANGE = {
    "bool": (0, 1),
    "char": (-(1 << 7), (1 << 7) - 1),
    "uchar": (0, (1 << 8) - 1),
    "short": (-(1 << 15), (1 << 15) - 1),
    "ushort": (0, (1 << 16) - 1),
    "int": (-(1 << 31), (1 << 31) - 1),
    "uint": (0, (1 << 32) - 1),
    "long": (-(1 << 63), (1 << 63) - 1),
    "ulong": (0, (1 << 64) - 1),
}
TYPE_BITS = {"int": 32, "uint": 32, "long": 64, "ulong": 64}
TYPE_RANK = {"int": 0, "uint": 1, "long": 2, "ulong": 3}
SAFE_UNTYPED = (0, (1 << 31) - 1)   # fits without wrap in int, uint, long and ulong
CASTS = set(TYPE_RANGE)
OUTPUT = re.compile(r"[0-9a-f]{16}_b\w*\.(metal|json)")   # what dmsh_build.py writes: <key>_b.metal, <key>_bg0.json ... (as its OUT_KEY); nothing else in the folder is a shader
BINARY = {"||": 1, "&&": 2, "|": 3, "^": 4, "&": 5, "==": 6, "!=": 6, "<": 7, ">": 7, "<=": 7, ">=": 7, "<<": 8, ">>": 8, "+": 9, "-": 9, "*": 10, "/": 10, "%": 10}


def tokens(text):
    # A reinterpreting cast preserves only the target integer type's full representable range; any other type is unbounded
    text = re.sub(r"\bas_type<(u?(?:char|short|int|long)|bool)>\s*\(", r"as_type_\1(", text)
    text = re.sub(r"\bas_type<\w+>\s*\(", "as_type(", text)
    out, i = [], 0
    while i < len(text):
        m = TOKEN.match(text, i)
        if not m:
            if text[i:].strip(): raise ValueError(text[i:])
            break
        out.append(m.group(1)); i = m.end()
    return out


def known(*values):
    return all(v is not None for v in values)


def _promote(kind):
    if kind is None: return None
    return kind if kind in TYPE_RANK else "int"


def _common_type(a, b):
    pa, pb = _promote(a), _promote(b)
    if pa is None or pb is None: return None
    return pa if TYPE_RANK[pa] >= TYPE_RANK[pb] else pb


def _fit(lo, hi, kind):
    """Wrap-safe conversion of mathematical interval [lo, hi] to MSL integer type `kind` (or None when unknown)."""
    if kind is None:
        if lo is not None and hi is not None and SAFE_UNTYPED[0] <= lo <= hi <= SAFE_UNTYPED[1]:
            return (lo, hi, None)
        return _UNBOUNDED
    tlo, thi = TYPE_RANGE[kind]
    if lo is not None and hi is not None and tlo <= lo <= hi <= thi:
        return (lo, hi, kind)
    return (tlo, thi, kind)


class Interval:
    """Overflow- and narrowing-safe bounds of integer expressions in one shader's MSL; definitions are evaluated once each, at most 32 deep."""
    def __init__(self, definitions):
        self.definitions, self.memo, self.depth = definitions, {}, 0

    def variable(self, name):
        if name in self.memo: return self.memo[name]
        if name not in self.definitions or self.depth > 32: return _UNBOUNDED
        self.memo[name] = _UNBOUNDED   # a cycle is unbounded
        self.depth += 1
        kind, text = self.definitions[name]
        try: lo, hi, _ = self._eval(text)
        finally: self.depth -= 1
        value = _fit(lo, hi, kind)
        self.memo[name] = value
        return value

    def _eval(self, text):
        try:
            self.toks, self.pos = tokens(text), 0
            value = self.ternary()
            if self.pos != len(self.toks): return _UNBOUNDED
            return value
        except (ValueError, IndexError, RecursionError):
            return _UNBOUNDED

    def expression(self, text):
        lo, hi, _ = self._eval(text)
        return (lo, hi)

    def peek(self): return self.toks[self.pos] if self.pos < len(self.toks) else None

    def take(self, want=None):
        t = self.toks[self.pos]
        if want is not None and t != want: raise ValueError(t)
        self.pos += 1
        return t

    def ternary(self):
        cond = self.binary(1)
        if self.peek() != "?": return cond
        self.take("?"); a = self.ternary(); self.take(":"); b = self.ternary()
        t = _common_type(a[2], b[2])
        al, ah, _ = _fit(a[0], a[1], t)
        bl, bh, _ = _fit(b[0], b[1], t)
        return (min(al, bl) if al is not None and bl is not None else None,
                max(ah, bh) if ah is not None and bh is not None else None, t)

    def binary(self, level):
        left = self.unary()
        while self.peek() in BINARY and BINARY[self.peek()] >= level:
            op = self.take(); right = self.binary(BINARY[op] + 1)
            left = self.combine(op, left, right)
        return left

    @staticmethod
    def combine(op, a, b):
        (al, ah, at), (bl, bh, bt) = a, b
        if op in ("||", "&&", "==", "!=", "<", ">", "<=", ">="): return (0, 1, "bool")
        if op in ("<<", ">>"):
            t = _promote(at)
            bits = TYPE_BITS.get(t, 32) if t is not None else 32
            if al is None or ah is None or bl is None or bh is None or bl != bh or bl < 0 or bl >= bits:
                return (*TYPE_RANGE[t], t) if t is not None else _UNBOUNDED
            if op == "<<":
                if al < 0: return (*TYPE_RANGE[t], t) if t is not None else _UNBOUNDED
                return _fit(al << bl, ah << bl, t)
            if al < 0 and t not in ("int", "long"):
                return (*TYPE_RANGE[t], t) if t is not None else _UNBOUNDED
            return _fit(al >> bl, ah >> bl, t)
        t = _common_type(at, bt)
        al, ah, _ = _fit(al, ah, t)
        bl, bh, _ = _fit(bl, bh, t)
        fallback = (*TYPE_RANGE[t], t) if t is not None else _UNBOUNDED
        if op == "+":
            if al is None or ah is None or bl is None or bh is None: return fallback
            return _fit(al + bl, ah + bh, t)
        if op == "-":
            if al is None or ah is None or bl is None or bh is None: return fallback
            return _fit(al - bh, ah - bl, t)
        if op == "*":
            if al is None or ah is None or bl is None or bh is None: return fallback
            p = (al * bl, al * bh, ah * bl, ah * bh)
            return _fit(min(p), max(p), t)
        if op == "/":
            if al is None or ah is None or bl is None or bh is None or bl != bh or bl <= 0 or al < 0: return fallback
            return _fit(al // bl, ah // bl, t)
        if op == "%":
            if bl is None or bh is None or bl != bh or bl <= 0: return fallback
            if al is not None and al >= 0:
                return _fit(0, min(ah, bl - 1) if ah is not None else bl - 1, t)
            return _fit(-(bl - 1), bl - 1, t)
        if op == "&":   # x & K with 0 <= K fits in [0, K] (when t is None, _fit requires K <= 2^31 - 1)
            caps = [h for l, h in ((al, ah), (bl, bh)) if l is not None and h is not None and l >= 0]
            return _fit(0, min(caps), t) if caps else fallback
        if op in ("|", "^"):
            if al is None or ah is None or bl is None or bh is None or al < 0 or bl < 0: return fallback
            return _fit(0, (1 << max(ah, bh).bit_length()) - 1, t)
        return _UNBOUNDED

    def unary(self):
        t = self.peek()
        if t == "-":
            self.take()
            lo, hi, kind = self.unary()
            pt = _promote(kind)
            if lo is None or hi is None:
                return (*TYPE_RANGE[pt], pt) if pt is not None else _UNBOUNDED
            return _fit(-hi, -lo, pt)
        if t == "+":
            self.take()
            lo, hi, kind = self.unary()
            return _fit(lo, hi, _promote(kind))
        if t == "!": self.take(); self.unary(); return (0, 1, "bool")
        if t in ("~", "*"): self.take(); self.unary(); return _UNBOUNDED   # complement; a dereference reads memory
        return self.postfix(self.primary())

    def postfix(self, value):
        p = self.peek()
        while p is not None and (p == "[" or p.startswith(".")):   # an array element or a member: unbounded
            if self.take() == "[": self.ternary(); self.take("]")
            value = _UNBOUNDED
            p = self.peek()
        return value

    def primary(self):
        t = self.take()
        if t == "(":
            v = self.ternary(); self.take(")"); return v
        if re.fullmatch(r"0[xX][0-9a-fA-F]+[uU]?|\d+[uU]?", t):
            u = t[-1] in "uU"
            raw = t[:-1] if u else t
            v = int(raw, 0)
            if u:
                if v <= 0xffffffff: return (v, v, "uint")
                if v <= 0xffffffffffffffff: return (v, v, "ulong")
                return _UNBOUNDED
            is_hex_oct = raw.startswith(("0x", "0X")) or (len(raw) > 1 and raw.startswith("0"))
            if v <= 0x7fffffff: return (v, v, "int")
            if is_hex_oct and v <= 0xffffffff: return (v, v, "uint")
            if v <= 0x7fffffffffffffff: return (v, v, "long")
            if is_hex_oct and v <= 0xffffffffffffffff: return (v, v, "ulong")
            return _UNBOUNDED
        if re.fullmatch(r"\d+\.\d*(?:[eE][-+]?\d+)?f?", t): return _UNBOUNDED
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\.\w+)*", t): raise ValueError(t)
        if self.peek() == "(":
            self.take("(")
            args = []
            if self.peek() != ")":
                args.append(self.ternary())
                while self.peek() == ",": self.take(","); args.append(self.ternary())
            self.take(")")
            return self.call(t, args)
        if re.fullmatch(r"_\d+", t):   # a temporary: its definition is in the same function
            save = (self.toks, self.pos)
            try: return self.variable(t)
            finally: self.toks, self.pos = save
        if t == "true": return (1, 1, "bool")
        if t == "false": return (0, 0, "bool")
        return _UNBOUNDED   # inputs, uniforms, vector components, constants we do not track

    @staticmethod
    def call(name, args):
        if name.startswith("as_type_") and len(args) == 1:
            t = name[8:]
            return (*TYPE_RANGE[t], t) if t in TYPE_RANGE else _UNBOUNDED
        if name in CASTS and len(args) == 1:
            lo, hi, _ = args[0]
            return _fit(lo, hi, name)
        if name in ("min", "max") and len(args) == 2:
            (al, ah, at), (bl, bh, bt) = args
            if at is not None and bt is not None and at != bt: return _UNBOUNDED
            t = at or bt
            al, ah, _ = _fit(al, ah, t)
            bl, bh, _ = _fit(bl, bh, t)
            if name == "min":
                hs = [h for h in (ah, bh) if h is not None]
                return (min(al, bl) if al is not None and bl is not None else None, min(hs) if hs else None, t)
            ls = [l for l in (al, bl) if l is not None]
            return (max(ls) if ls else None, max(ah, bh) if ah is not None and bh is not None else None, t)
        if name == "clamp" and len(args) == 3:
            (_, _, xt), (ll, lh, lt), (hl, hh, ht) = args
            types = {k for k in (xt, lt, ht) if k is not None}
            if len(types) > 1: return _UNBOUNDED
            t = next(iter(types), None)
            ll, lh, _ = _fit(ll, lh, t)
            hl, hh, _ = _fit(hl, hh, t)
            if lh is None or hl is None or lh > hl:
                return (*TYPE_RANGE[t], t) if t is not None else _UNBOUNDED
            return (ll, hh, t)
        return _UNBOUNDED


def c1_span(json_path):
    """Bytes a shared bank gives the shader's c1: its data rounded up to 256 bytes plus the 256-byte zero gap (nvn_mtl.m c1_store); None when the reflection has no c1."""
    return c1_span_of(read_bytes(json_path))


def definitions_of(source):
    """Integer temporaries written only where they are declared. A variable assigned again (a loop counter, a value merged from branches) is left out, so it reads as unbounded.
    A name may be declared more than once with the same text: vertex shaders carry a copy of the main function (main0_z, dmsh_entry.py vs_depth); differing declarations are left out too"""
    writes, decls, counts = {}, {}, {}
    if "++" in source or "--" in source:
        for m in ASSIGNMENT.finditer(source):
            name = m.group(1) or m.group(2) or m.group(3); writes[name] = writes.get(name, 0) + 1
    else:   # the same matches, about four times as fast (the translator's MSL has no ++ or --)
        for name in ASSIGNED.findall(source): writes[name] = writes.get(name, 0) + 1
    for kind, name, text in DEFINITION.findall(source):
        decls.setdefault(name, set()).add((kind, text.strip())); counts[name] = counts.get(name, 0) + 1
    return {name: next(iter(d)) for name, d in decls.items() if len(d) == 1 and writes.get(name, 0) == counts[name]}


class Definitions:
    """definitions_of(source) for Interval, made when the first temporary is looked up. Most indices are literals or expressions without one (of Tears of the Kingdom's shaders with a c1
    read, 2% have a temporary in an index), and the scans definitions_of makes were most of what a shader cost both tools"""
    def __init__(self, source): self.source, self.made = source, None

    def all(self):
        if self.made is None: self.made = definitions_of(self.source)
        return self.made

    def __contains__(self, name): return name in self.all()
    def __getitem__(self, name): return self.all()[name]


def proven(index, definitions, span):
    low, high = Interval(definitions).expression(index)
    return span is not None and low is not None and high is not None and low >= 0 and 16 * (high + 1) <= span


def outputs(version_dir, ext):
    """The names of the shader build's .<ext> outputs in version_dir, sorted. Other files are left out: on an exFAT or FAT drive macOS writes a binary AppleDouble `._<name>` beside each file"""
    return [n for n in sorted(romfs.os.listdir(version_dir)) if (m := OUTPUT.fullmatch(n)) and m.group(1) == ext]


# Each shader's answer follows from its own files alone (its .metal and its reflection json) and from these tools' code, so with DMSH_TABLE_MEMO set to a folder (the NSP script sets its
# shader cache folder) c1_guard.py and cb_extent.py keep it there as <tool>.memo: a line per shader, the SHA-256 of the files it read, then its answer. A build that restores every shader
# from the cache gives back the same files, so the tables are made again from the memo instead of the analysis: about 100 s of a 42,848-shader game's reuse build (Ocarina of Time), the
# progress bar at 99% meanwhile. The memo's first line is the tools' fingerprint; another one (an edit to these files) starts it empty. It keeps the answers of the last run only
MEMO_ENV = "DMSH_TABLE_MEMO"
MEMO_CODE = ("c1_guard.py", "cb_extent.py", "dmsh_abi.py", os.path.join("..", "nvn", "dmsh_abi.h"))   # cb_extent.py runs this file's interval arithmetic and the binding kinds
# dmsh_abi.py reads from the header when it loads: a header-only edit of a kind changes cb_extent.py's answer for the same files
_memo = None   # the worker processes' copy of the memo ({digest: answer}); None without one, and then nothing is hashed


def memo_path(tool):
    folder = os.environ.get(MEMO_ENV)
    return os.path.join(folder, tool + ".memo") if folder else None


def memo_fingerprint(tool):
    h = hashlib.sha256(tool.encode())
    for name in MEMO_CODE:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), name), "rb") as stream: h.update(b"\0" + stream.read())
    return h.hexdigest()


def memo_load(tool):
    """{digest: answer} of the tool's last run; empty when there is none, it is unreadable or another version of the tools made it"""
    path = memo_path(tool)
    if not path: return None
    try:
        with open(path, encoding="utf-8") as stream:
            if stream.readline().rstrip("\n") != "# " + memo_fingerprint(tool): return {}
            return dict(line.rstrip("\n").split("\t", 1) for line in stream if "\t" in line)
    except (OSError, ValueError):
        return {}


def memo_save(tool, answers):   # answers: [(digest, answer)] of this run; a memo that cannot be written only costs the next run its time
    path = memo_path(tool)
    if not path: return
    tmp = f"{path}.tmp-{os.getpid()}"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8", newline="") as stream:
            stream.write("# " + memo_fingerprint(tool) + "\n")
            stream.writelines(f"{digest}\t{answer}\n" for digest, answer in dict(answers).items())
        os.replace(tmp, path)
    except OSError:
        try: os.unlink(tmp)
        except OSError: pass


def _memo_start(memo):   # the pool's initializer
    global _memo
    _memo = memo


def memo_map(tool, worker, jobs):
    """pool.map of worker over jobs, every core, in order, with the memo given to each process; worker returns (digest or None, answer, its own value), and answers are strings without tabs
    or newlines. → the workers' own values"""
    memo = memo_load(tool)
    with multiprocessing.Pool(initializer=_memo_start, initargs=(memo,)) as pool:   # map keeps the sorted order, so the list is the same as one core's
        results = pool.map(worker, jobs, chunksize=64)
    if memo is not None: memo_save(tool, [(digest, answer) for digest, answer, _ in results if digest])
    return [value for _, _, value in results]


def memo_digest(*files):   # the files' bytes (None: missing), as the memo's key
    h = hashlib.sha256()
    for data in files: h.update(b"none\0" if data is None else b"%d\0" % len(data) + data)
    return h.hexdigest()


CHAIN_LABEL = re.compile(rb'("chain"\s*:\s*")[^"]*"')   # a reflection's chain version, as dmsh_build.py writes it (and writes it again in an output it restores from its cache)


def memo_reflection(data):
    """A reflection json's bytes as the memo's key takes them (None: missing): without the chain version it names. Neither tool reads that (c1_guard.py takes the c1 data's length,
    cb_extent.py the bindings), and after a chain change every reflection names the new one: every digest missed, and both analyses ran whole on shaders whose MSL and reflection
    were otherwise what they had been (Ocarina of Time, 42,848 shaders: 86 s of the build after each chain change)"""
    return None if data is None else CHAIN_LABEL.sub(rb'\1"', data, count=1)


def memo_answer(files, compute):   # (digest, answer): the memo's when it holds the files, else compute()'s; no digest without a memo
    if _memo is None: return None, compute()
    digest = memo_digest(*files)
    answer = _memo.get(digest)
    return digest, compute() if answer is None else answer


def read_bytes(path):
    try:
        with romfs.open(path, "rb") as stream: return stream.read()
    except OSError:
        return None


def text_of(data):   # what romfs.open(path, encoding="utf-8") reads: UTF-8, universal newlines
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def c1_span_of(data):   # c1_span on the reflection's bytes (None: missing)
    if data is None: return None
    try: length = len(json.loads(text_of(data)).get("c1") or "") // 2
    except ValueError: return None
    return (length + 255) // 256 * 256 + 256


def unproven_in(source, reflection):   # whether one of the shader's c1 reads is not proven bounded: its MSL, its reflection json's bytes
    accesses = set(ACCESS.findall(source))
    if not accesses: return False
    definitions, span = Definitions(source), c1_span_of(reflection)
    return not all(proven(index, definitions, span) for index in accesses)


def unproven(job):
    """(version dir, a .metal file name) → (memo digest, answer, the shader's key when one of its c1 reads is not proven bounded, else None). Each shader is checked on its own, so main()
    spreads them over every core, as cb_extent.py does (Breath of the Wild's 19,592 libraries, FINAL FANTASY RESONANCE's 73,496: minutes on one core)"""
    version_dir, name = job
    key = name[:-len("_b.metal")] if name.endswith("_b.metal") else name[:-6]
    with romfs.open(os.path.join(version_dir, name), "rb") as stream: metal = stream.read()
    reflection = read_bytes(os.path.join(version_dir, key + "_b.json"))
    digest, answer = memo_answer((metal, memo_reflection(reflection)), lambda: "u" if unproven_in(text_of(metal), reflection) else "-")
    return digest, answer, key if answer == "u" else None


def write_table(lib, output, lines):
    """Writes a table the host takes beside library lib: its header (the library's chain version and the profile inputs it was built from), then lines. A table that already
    holds the same bytes is left untouched (bytes and modification time), so a shader build that changes nothing changes no packed file."""
    text = f"{shader_lib.table_head(lib)}\n" + "".join(line + "\n" for line in lines)
    try:
        with open(output, encoding="utf-8", newline="") as stream:
            if stream.read() == text: return False
    except (OSError, UnicodeDecodeError): pass
    parent = os.path.dirname(output)
    if parent: os.makedirs(parent, exist_ok=True)
    with open(output, "w", encoding="utf-8", newline="") as stream: stream.write(text)
    return True


def main():
    if len(sys.argv) != 3:
        raise SystemExit(f"usage: {sys.argv[0]} <dmsh_b version dir> <output tsv>")
    lib, output = map(os.path.abspath, sys.argv[1:])
    version_dir = str(shader_lib.view(lib))   # its folder or its one file, read in place
    jobs = [(version_dir, name) for name in outputs(version_dir, "metal")]
    keys = [key for key in memo_map("c1_guard", unproven, jobs) if key]
    write_table(lib, output, keys)
    print(f"not proven bounded: {len(keys)} shaders")


if __name__ == "__main__":
    main()
