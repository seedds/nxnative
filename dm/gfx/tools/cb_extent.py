#!/usr/bin/env python3
# cb_extent.py <dmsh_b version dir> <output tsv>: how far into each uniform slot (cbuf binding) a shader can read, from the translated MSL. A line lists, per shader key, the slots whose
# reads are all proven to stay inside the first <bytes> bytes: `<key>\t<reg>:<bytes> ...` (reg as in the reflection json, bytes a multiple of 16). A slot left out may be read anywhere in its
# binding. Indices are bounded with c1_guard.py's interval arithmetic; any other use of the binding's name (a pointer handed on, a member other than _m0) leaves the slot out.
# `s<reg>` marks a storage slot the shader never writes (unwritten); the host notes GPU writes for every other storage binding (nvn_mtl.m sbw_note).
# The host (nvn_mtl.m cb_ext) reads only that much of a binding when it has to copy one: a uniform block the game updates in part inside a render pass (ubp_get). Breath of the Wild binds
# a 64 KiB block to the vertex stage and updates its first 64 bytes 221 times a frame, while its vertex shaders read at most 544 bytes of it.
# The host loads the table only when its header names its library's chain version and inputs stamp (like c1_full.tsv); dmsh_build.py makes it after each full build
import json
import math
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from c1_guard import Definitions, Interval, memo_answer, memo_map, memo_reflection, outputs, read_bytes, text_of, write_table   # noqa: E402  (memo_map: DMSH_TABLE_MEMO, see c1_guard.py)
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
            if low is None or top is None or low < 0: high = None; break
            high = max(high, top)
        if high is None or 16 * (high + 1) >= MAX: continue
        out[b["reg"]] = 16 * (high + 1)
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


_MAIN0_VS = re.compile(r"\bvertex\s+main0_out\s+main0\([^\n]*\)\s*\{(.*?)\n\}", re.S)
_MAIN0_IN = re.compile(r"struct\s+main0_in\s*\{(.*?)\};", re.S)
_ATTR_DECL = re.compile(r"\b(\w+)\s+\[\[attribute\((\d+)\)\]\]")
_POS_ASSIGN = re.compile(r"out\.gl_Position\.([xyzw])\s*=\s*([^;]+);")
_SSA_DEF = re.compile(r"^\s*(float|int|uint|bool)\s+(_\w+)\s*=\s*(.+?);\s*$")
_VAR_ASSIGN = re.compile(r"^\s*(?:(?:float|int|uint|bool)\s+)?(_\w+)\s*(?:=(?!=)|[-+*/%&|^]=|<<=|>>=|\+\+|--)")
_CLIP_DIST = re.compile(r"clip_distance|ClipDistance")
_FLOAT_LIT = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?f?$")
_UBO_COMP = re.compile(r"^\(\*spvDescriptorSet0\.vp_c(\d+)\)\._m0\[(\d+)\]\.([xyzw])$")
_IN_COMP = re.compile(r"^in\.(\w+)\.([xyzw])$")


def _f32(v):
    return struct.unpack("<f", struct.pack("<f", float(v)))[0]


def _i32(v):
    v = int(v) & ((1 << 32) - 1)
    return v - (1 << 32) if v >= (1 << 31) else v


def _u32(v):
    return int(v) & ((1 << 32) - 1)


def _as_i32_from_f32(v):
    return struct.unpack("<i", struct.pack("<f", float(v)))[0]


def _as_f32_from_i32(v):
    return struct.unpack("<f", struct.pack("<i", _i32(v)))[0]


def _split_top(s, sep):
    out, depth, start = [], 0, 0
    for i, c in enumerate(s):
        if c == "(": depth += 1
        elif c == ")": depth -= 1
        elif depth == 0 and c == sep:
            out.append(s[start:i].strip()); start = i + 1
    out.append(s[start:].strip())
    return out


def _strip_parens(s):
    s = s.strip()
    while s.startswith("(") and s.endswith(")"):
        depth, ok = 0, True
        for i, c in enumerate(s):
            if c == "(": depth += 1
            elif c == ")": depth -= 1
            if depth == 0 and i < len(s) - 1: ok = False; break
        if not ok: break
        s = s[1:-1].strip()
    return s


def _eval_vid_expr(expr, env, vid):
    """Evaluate a pure branchless MSL scalar expression depending only on gl_VertexIndex and constants."""
    if "as_type<" in expr:
        expr = expr.replace("as_type<int>(", "__asi(").replace("as_type<uint>(", "__asu(").replace("as_type<float>(", "__asf(")
    s = _strip_parens(expr)
    if s in env: return env[s]
    if s == "gl_VertexIndex": return ("u", _u32(vid))
    if s == "true": return ("b", True)
    if s == "false": return ("b", False)
    if re.fullmatch(r"[+-]?\d+u", s): return ("u", _u32(int(s[:-1])))
    if re.fullmatch(r"[+-]?\d+", s): return ("i", _i32(int(s)))
    if _FLOAT_LIT.match(s): return ("f", _f32(float(s.rstrip("f"))))
    # Ternary cond ? a : b
    depth = 0
    qpos = cpos = -1
    for i, c in enumerate(s):
        if c == "(": depth += 1
        elif c == ")": depth -= 1
        elif depth == 0 and c == "?" and qpos < 0: qpos = i
        elif depth == 0 and c == ":" and qpos >= 0: cpos = i; break
    if qpos >= 0 and cpos > qpos:
        cond = _eval_vid_expr(s[:qpos], env, vid)
        if cond is None: return None
        return _eval_vid_expr(s[qpos + 1:cpos] if cond[1] else s[cpos + 1:], env, vid)
    # Binary operators by lowest precedence
    for ops in (("==", "!="), ("<=", ">=", "<", ">"), ("|",), ("^",), ("&",), ("<<", ">>"), ("+", "-"), ("*", "/")):
        depth = 0
        for i in range(len(s) - 1, 0, -1):
            c = s[i]
            if c == ")": depth += 1
            elif c == "(": depth -= 1
            if depth != 0: continue
            matched = None
            for op in ops:
                if len(op) == 2 and i >= 1 and s[i - 1:i + 1] == op: matched = (i - 1, op); break
                if len(op) == 1 and c == op:
                    if op in "+-" and (s[i - 1] in "eE" or not s[:i].strip() or s[:i].strip()[-1] in "(+-*/&|^<>!=?:,"): continue
                    if op in "<>" and (s[i - 1] == op or (i + 1 < len(s) and s[i + 1] in "=<>" )): continue
                    if op == "&" and (s[i - 1] == "&" or (i + 1 < len(s) and s[i + 1] == "&")): continue
                    if op == "|" and (s[i - 1] == "|" or (i + 1 < len(s) and s[i + 1] == "|")): continue
                    matched = (i, op); break
            if not matched: continue
            pos, op = matched
            lhs = _eval_vid_expr(s[:pos], env, vid)
            rhs = _eval_vid_expr(s[pos + len(op):], env, vid)
            if lhs is None or rhs is None: return None
            lt, lv = lhs; rt, rv = rhs
            if op == "==": return ("b", lv == rv)
            if op == "!=": return ("b", lv != rv)
            if op == "<":  return ("b", lv < rv)
            if op == "<=": return ("b", lv <= rv)
            if op == ">":  return ("b", lv > rv)
            if op == ">=": return ("b", lv >= rv)
            if lt == "f" or rt == "f":
                a, b = _f32(lv), _f32(rv)
                if op == "+": return ("f", _f32(a + b))
                if op == "-": return ("f", _f32(a - b))
                if op == "*": return ("f", _f32(a * b))
                if op == "/": return None if b == 0.0 else ("f", _f32(a / b))
                return None
            out_t = "u" if (lt == "u" or rt == "u") else "i"
            fn = _u32 if out_t == "u" else _i32
            if op == "+": return (out_t, fn(lv + rv))
            if op == "-": return (out_t, fn(lv - rv))
            if op == "*": return (out_t, fn(lv * rv))
            if op == "&": return (out_t, fn(lv & rv))
            if op == "|": return (out_t, fn(lv | rv))
            if op == "^": return (out_t, fn(lv ^ rv))
            if op == "<<": return (out_t, fn(lv << (rv & 31)))
            if op == ">>": return (out_t, _u32(_u32(lv) >> (rv & 31)) if out_t == "u" else _i32(lv >> (rv & 31)))
            return None
    # Unary minus / not
    if s.startswith("-"):
        v = _eval_vid_expr(s[1:], env, vid)
        if v is None: return None
        return ("f", _f32(-v[1])) if v[0] == "f" else ("i", _i32(-v[1]))
    if s.startswith("!"):
        v = _eval_vid_expr(s[1:], env, vid)
        return None if v is None else ("b", not v[1])
    # Function calls / casts
    for prefix, kind in (("__asi(", "asi"), ("__asu(", "asu"), ("__asf(", "asf"),
                         ("int(", "ci"), ("uint(", "cu"), ("float(", "cf"), ("fma(", "fma")):
        if s.startswith(prefix) and s.endswith(")"):
            inner = s[len(prefix):-1]
            if kind == "fma":
                parts = _split_top(inner, ",")
                if len(parts) != 3: return None
                vals = [_eval_vid_expr(x, env, vid) for x in parts]
                if any(v is None for v in vals): return None
                return ("f", _f32(_f32(vals[0][1]) * _f32(vals[1][1]) + _f32(vals[2][1])))
            v = _eval_vid_expr(inner, env, vid)
            if v is None: return None
            if kind == "ci": return ("i", _i32(v[1]))
            if kind == "cu": return ("u", _u32(v[1]))
            if kind == "cf": return ("f", _f32(v[1]))
            if kind == "asi": return ("i", _as_i32_from_f32(v[1]) if v[0] == "f" else _i32(v[1]))
            if kind == "asu": return ("u", _u32(_as_i32_from_f32(v[1])) if v[0] == "f" else _u32(v[1]))
            if kind == "asf": return ("f", _f32(v[1]) if v[0] == "f" else _as_f32_from_i32(v[1]))
    return None


def _tri_covers_unit_square(pts):
    """Return +1 (CCW), -1 (CW), or 0 if triangle pts=[(x0,y0),(x1,y1),(x2,y2)] does not cover [-1,1]^2."""
    (x0, y0), (x1, y1), (x2, y2) = pts
    area2 = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
    if abs(area2) < 1e-6: return 0
    s = 1.0 if area2 > 0.0 else -1.0
    edges = ((x0, y0, x1 - x0, y1 - y0), (x1, y1, x2 - x1, y2 - y1), (x2, y2, x0 - x2, y0 - y2))
    for cx, cy in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)):
        for ex, ey, dx, dy in edges:
            if s * (dx * (cy - ey) - dy * (cx - ex)) < -1e-6: return 0
    return 1 if area2 > 0.0 else -1


def _parse_affine_attr(expr, defs):
    """If expr is affine in in.<m>.<c> with literal float constants, return (m, c, scale, offset); else None."""
    seen = set()
    def go(e):
        s = _strip_parens(e)
        if _FLOAT_LIT.match(s): return (None, None, 0.0, float(s.rstrip("f")))
        m = _IN_COMP.match(s)
        if m: return (m.group(1), m.group(2), 1.0, 0.0)
        if s in defs and s not in seen:
            seen.add(s); r = go(defs[s]); seen.remove(s); return r
        if s.startswith("-"):
            r = go(s[1:])
            return None if r is None else (r[0], r[1], -r[2], -r[3])
        if s.startswith("fma(") and s.endswith(")"):
            parts = _split_top(s[4:-1], ",")
            if len(parts) == 3:
                a, b, c = go(parts[0]), go(parts[1]), go(parts[2])
                if a and b and c and c[0] is None:
                    if a[0] is not None and b[0] is None: return (a[0], a[1], a[2] * b[3], a[3] * b[3] + c[3])
                    if b[0] is not None and a[0] is None: return (b[0], b[1], b[2] * a[3], b[3] * a[3] + c[3])
        for op in ("+", "-", "*"):
            depth = 0
            for i in range(len(s) - 1, 0, -1):
                ch = s[i]
                if ch == ")": depth += 1
                elif ch == "(": depth -= 1
                elif depth == 0 and ch == op:
                    if op in "+-" and (s[i - 1] in "eE" or not s[:i].strip() or s[:i].strip()[-1] in "(+-*,"): continue
                    a, b = go(s[:i]), go(s[i + 1:])
                    if not a or not b: continue
                    if op == "*":
                        if a[0] is not None and b[0] is None: return (a[0], a[1], a[2] * b[3], a[3] * b[3])
                        if b[0] is not None and a[0] is None: return (b[0], b[1], b[2] * a[3], b[3] * a[3])
                    elif op == "+":
                        if a[0] is not None and b[0] is None: return (a[0], a[1], a[2], a[3] + b[3])
                        if b[0] is not None and a[0] is None: return (b[0], b[1], b[2], b[3] + a[3])
                    elif op == "-":
                        if a[0] is not None and b[0] is None: return (a[0], a[1], a[2], a[3] - b[3])
                        if b[0] is not None and a[0] is None: return (b[0], b[1], -b[2], a[3] - b[3])
        return None
    r = go(expr)
    if r and r[0] is not None and math.isfinite(r[2]) and math.isfinite(r[3]) and abs(r[2]) > 1e-6:
        return r
    return None


def _peel_call(s, prefix):
    """If s is exactly prefix + '(' + inner + ')' with balanced parens, return inner; else None."""
    if not (s.startswith(prefix + "(") and s.endswith(")")): return None
    depth = 0
    for i in range(len(prefix), len(s)):
        c = s[i]
        if c == "(": depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0: return s[len(prefix) + 1:i] if i == len(s) - 1 else None
    return None


def _unwrap_int_or_float(expr, defs):
    """Strip outer as_type<float>/as_type<int> and chase single-def SSA aliases."""
    seen, cur = set(), _strip_parens(expr)
    while True:
        inner = _peel_call(cur, "as_type<float>")
        if inner is not None: cur = _strip_parens(inner); continue
        inner = _peel_call(cur, "as_type<int>")
        if inner is not None: cur = _strip_parens(inner); continue
        if cur in defs and cur not in seen:
            seen.add(cur); cur = _strip_parens(defs[cur]); continue
        break
    return cur


def _parse_ubo_comp(expr, defs):
    """If expr resolves to (*spvDescriptorSet0.vp_c<k>)._m0[<v>].<c>, return (slot, vec, comp); else None."""
    cur = _unwrap_int_or_float(expr, defs)
    um = _UBO_COMP.match(cur)
    if not um: return None
    slot = int(um.group(1)) - 3
    vec = int(um.group(2))
    comp = "xyzw".index(um.group(3))
    if slot < 0 or slot >= 16 or vec >= 4096: return None
    return (slot, vec, comp)


def _parse_fmnmx_pair(expr, defs, op_name):
    """Match precise::<op_name>(A, B), <op_name>(A, B), or Ryujinx's signed-zero tie-break FMNMX idiom."""
    cur = _unwrap_int_or_float(expr, defs)
    for pref in (f"precise::{op_name}(", f"{op_name}("):
        if cur.startswith(pref) and cur.endswith(")"):
            parts = _split_top(cur[len(pref):-1], ",")
            if len(parts) == 2: return (parts[0], parts[1])
    # Ryujinx FMNMX idiom: cond ? tie : as_type<int>(precise::<op_name>(A, B))
    # where cond is ((a_bits | b_bits) << 1) == 0 and tie is (a_bits & b_bits) [max] or (a_bits | b_bits) [min].
    depth, qpos, cpos = 0, -1, -1
    for i, c in enumerate(cur):
        if c == "(": depth += 1
        elif c == ")": depth -= 1
        elif depth == 0 and c == "?" and qpos < 0: qpos = i
        elif depth == 0 and c == ":" and qpos >= 0: cpos = i; break
    if qpos < 0 or cpos <= qpos: return None
    cond_s = _unwrap_int_or_float(cur[:qpos], defs)
    tie_s = _unwrap_int_or_float(cur[qpos + 1:cpos], defs)
    rhs_s = _unwrap_int_or_float(cur[cpos + 1:], defs)
    # rhs must be precise::<op_name>(A, B)
    mm = None
    for pref in (f"precise::{op_name}(", f"{op_name}("):
        if rhs_s.startswith(pref) and rhs_s.endswith(")"):
            parts = _split_top(rhs_s[len(pref):-1], ",")
            if len(parts) == 2: mm = (parts[0], parts[1]); break
    if not mm: return None
    # Verify cond checks ((A|B) << 1) == 0 (signed-zero tie only) and tie is A&B (max) or A|B (min)
    m_eq = re.fullmatch(r"(.+?)\s*==\s*0u?", cond_s)
    if not m_eq: return None
    sh_s = _unwrap_int_or_float(m_eq.group(1), defs)
    m_sh = re.fullmatch(r"(.+?)\s*<<\s*1u?", sh_s)
    if not m_sh: return None
    or_s = _unwrap_int_or_float(m_sh.group(1), defs)
    if "|" not in or_s: return None
    oa, ob = [x.strip() for x in or_s.split("|", 1)]
    ua, ub = _unwrap_int_or_float(oa, defs), _unwrap_int_or_float(ob, defs)
    ma, mb = _unwrap_int_or_float(mm[0], defs), _unwrap_int_or_float(mm[1], defs)
    if {ua, ub} != {ma, mb}: return None
    if op_name == "min":
        if tie_s != or_s: return None
    else:
        if "&" not in tie_s: return None
        ta, tb = [x.strip() for x in tie_s.split("&", 1)]
        if {_unwrap_int_or_float(ta, defs), _unwrap_int_or_float(tb, defs)} != {ma, mb}: return None
    return mm


def _parse_ubo_clamp(expr, defs):
    """If expr is clamp(u0, u1, u2) == min(max(u0, u1), u2) of three vertex UBO floats, return (u0, u1, u2); else None."""
    cur = _unwrap_int_or_float(expr, defs)
    for pref in ("precise::clamp(", "clamp("):
        if cur.startswith(pref) and cur.endswith(")"):
            parts = _split_top(cur[len(pref):-1], ",")
            if len(parts) == 3:
                u0, u1, u2 = _parse_ubo_comp(parts[0], defs), _parse_ubo_comp(parts[1], defs), _parse_ubo_comp(parts[2], defs)
                if u0 is not None and u1 is not None and u2 is not None:
                    return (u0, u1, u2)
    mn = _parse_fmnmx_pair(expr, defs, "min")
    if mn:
        mx = _parse_fmnmx_pair(mn[0], defs, "max")
        u2 = _parse_ubo_comp(mn[1], defs)
        if mx and u2:
            u0, u1 = _parse_ubo_comp(mx[0], defs), _parse_ubo_comp(mx[1], defs)
            if u0 and u1: return (u0, u1, u2)
        mx = _parse_fmnmx_pair(mn[1], defs, "max")
        u2 = _parse_ubo_comp(mn[0], defs)
        if mx and u2:
            u0, u1 = _parse_ubo_comp(mx[0], defs), _parse_ubo_comp(mx[1], defs)
            if u0 and u1: return (u0, u1, u2)
    return None


def fs_cover(source):
    """Prove whether vertex shader main0 can cover [-1,1]^2 for first-draw LoadActionDontCare:
    returns 'fv+<z>' / 'fv-<z>' (gl_VertexIndex fullscreen triangle) or 'fa<attr>:<w1>:<sx>:<ox>:<sy>:<oy>:<zspec>'."""
    m = _MAIN0_VS.search(source)
    if not m: return ""
    body = m.group(1)
    if _CLIP_DIST.search(body): return ""
    # Parse only top-level (brace depth 0) definitions and gl_Position assignments; reject early returns,
    # conditional gl_Position writes, or variables mutated inside nested control flow or reassigned.
    depth, last, defs_ordered, defs, mutated = 0, {}, [], {}, set()
    for line in body.splitlines():
        st = line.strip()
        if not st: continue
        if depth > 0:
            if re.search(r"\breturn\b", st) or "out.gl_Position" in st: return ""
            vm = _VAR_ASSIGN.match(st)
            if vm: mutated.add(vm.group(1))
        else:
            am = _POS_ASSIGN.search(st)
            if am:
                rhs = am.group(2).strip()
                if not (am.group(1) == "z" and "out.gl_Position.z" in rhs):
                    last[am.group(1)] = rhs
            else:
                dm = _SSA_DEF.match(st)
                if dm:
                    ty, name, rhs = dm.group(1), dm.group(2), dm.group(3).strip()
                    if name in defs: mutated.add(name)
                    else: defs[name] = rhs; defs_ordered.append((ty, name, rhs))
                else:
                    vm = _VAR_ASSIGN.match(st)
                    if vm: mutated.add(vm.group(1))
        depth += st.count("{") - st.count("}")
    if depth != 0 or not all(k in last for k in ("x", "y", "z", "w")): return ""
    for name in mutated: defs.pop(name, None)
    defs_ordered = [(ty, name, rhs) for ty, name, rhs in defs_ordered if name not in mutated]

    # 1. gl_VertexIndex-only fullscreen triangle (no vertex attributes or UBOs needed for gl_Position)
    if "gl_VertexIndex" in body:
        pts, zs, ok = [], [], True
        for vid in (0, 1, 2):
            env = {}
            for ty, name, rhs in defs_ordered:
                val = _eval_vid_expr(rhs, env, vid)
                if val is not None:
                    tcode = {"float": "f", "int": "i", "uint": "u", "bool": "b"}[ty]
                    if tcode == "f": env[name] = ("f", _f32(val[1]))
                    elif tcode == "i": env[name] = ("i", _i32(val[1]))
                    elif tcode == "u": env[name] = ("u", _u32(val[1]))
                    else: env[name] = ("b", bool(val[1]))
            pos = [_eval_vid_expr(last[c], env, vid) for c in "xyzw"]
            if any(v is None or not math.isfinite(v[1]) for v in pos) or pos[3][1] <= 0.0: ok = False; break
            w = float(pos[3][1])
            pts.append((float(pos[0][1]) / w, float(pos[1][1]) / w))
            zs.append(float(pos[2][1]) / w)
        if ok:
            wind = _tri_covers_unit_square(pts)
            if wind and all(-1.0 - 1e-6 <= z <= 1.0 + 1e-6 for z in zs):
                zmode = 0 if all(-1e-6 <= z <= 1.0 + 1e-6 for z in zs) else 1
                return f"fv{'+' if wind > 0 else '-'}{zmode}"

    # 2. Attribute-driven affine clip position (covers agl in.attr.xy * 2.0 and pass-through in.attr.xy)
    in_m = _MAIN0_IN.search(source)
    if not in_m: return ""
    attrs = {am.group(1): int(am.group(2)) for am in _ATTR_DECL.finditer(in_m.group(1))}
    ax = _parse_affine_attr(last["x"], defs)
    ay = _parse_affine_attr(last["y"], defs)
    if not ax or not ay or ax[0] != ay[0] or ax[1] != "x" or ay[1] != "y" or ax[0] not in attrs: return ""
    attr_idx = attrs[ax[0]]
    if attr_idx < 0 or attr_idx >= 16: return ""
    def _chase(expr):
        seen, cur = set(), _strip_parens(expr)
        while cur in defs and cur not in seen:
            seen.add(cur); cur = _strip_parens(defs[cur])
        return cur
    w_expr = _chase(last["w"])
    if _FLOAT_LIT.match(w_expr) and abs(float(w_expr.rstrip("f")) - 1.0) < 1e-6:
        w1 = 1
    else:
        wm = _IN_COMP.match(w_expr)
        if wm and wm.group(1) == ax[0] and wm.group(2) == "w": w1 = 0
        else: return ""
    z_expr = _chase(last["z"])
    if _FLOAT_LIT.match(z_expr):
        zf = float(z_expr.rstrip("f"))
        if not math.isfinite(zf): return ""
        zspec = f"c{zf:g}"
    elif (az := _parse_affine_attr(last["z"], defs)) and az[0] == ax[0] and az[1] == "z":
        zspec = f"a{az[2]:g}:{az[3]:g}"
    elif (um := _parse_ubo_comp(z_expr, defs)):
        zspec = f"u{um[0]}:{um[1]}:{um[2]}"
    elif (uc := _parse_ubo_clamp(last["z"], defs)):
        (s0, v0, c0), (s1, v1, c1), (s2, v2, c2) = uc
        zspec = f"uc{s0}:{v0}:{c0}:{s1}:{v1}:{c1}:{s2}:{v2}:{c2}"
    else:
        return ""
    return f"fa{attr_idx}:{w1}:{ax[2]:g}:{ax[3]:g}:{ay[2]:g}:{ay[3]:g}:{zspec}"


def tokens(reflection, metal):
    """The slots of a table line ("reg:bytes ... s<reg> ... fv.../fa...") from a shader's reflection json and its MSL (bytes; None: missing), or "" for no line"""
    if reflection is None: return ""
    try:
        j = json.loads(text_of(reflection))
        bindings = j.get("bindings") or []
        is_vs = isinstance(j.get("raster"), dict) and "pos_attr" in j["raster"]
        if not is_vs and not any(b.get("kind") in (abi.KIND_CBUF, abi.KIND_SBUF) for b in bindings): return ""
        if metal is None: return ""
        source = text_of(metal)
    except ValueError:
        return ""
    toks = [f"{r}:{n}" for r, n in sorted(extents(source, bindings).items())] + [f"s{r}" for r in unwritten(source, bindings)]
    if is_vs:
        fc = fs_cover(source)
        if fc: toks.append(fc)
    return " ".join(toks)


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
    slots = sum(len(re.findall(r"(?:^| )\d+:\d+", r.split("\t", 1)[1])) for r in rows)
    ro = sum(len(re.findall(r"(?:^| )s\d+", r.split("\t", 1)[1])) for r in rows)
    fs = sum(len(re.findall(r"(?:^| )f[va]", r.split("\t", 1)[1])) for r in rows)
    header = "# shader key, then reg:bytes for each uniform slot whose reads stay inside its first bytes, s<reg> for each storage slot it never writes, and fv/fa fullscreen VS proofs (cb_extent.py)"
    write_table(lib, output, [header, *rows])
    print(f"bounded uniform reads: {slots} slots; storage slots never written: {ro}; fullscreen vs: {fs}; {len(rows)} shaders")


if __name__ == "__main__":
    main()
