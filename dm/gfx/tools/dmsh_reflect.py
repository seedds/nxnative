#!/usr/bin/env python3
# Reflection of a translated shader's MSL (spirv-cross's output), for dmsh_build.py: its vertex attributes, the bindings the host lays out (reflect, with the c2 handle decoding and
# the pool arrays it rewrites, pool_arrays), the driver segment words it reads (drv_reads) and those the replay does not fill (unfillable), and a pixel shader's raster facts
# (raster_facts). Functions of the MSL text and the library ABI (dmsh_abi.py) only, with no build state, so tests import them. Part of the translation chain (dmsh_chain.FILES)
# and of every shader's cache key (dmsh_build.py CODE_FP): what they find goes into the shader's library and its reflection json.
import bisect
import itertools
import math, re, struct
import dmsh_abi as abi, dmsh_fetch, dmsh_geometry

# The NVN driver's constant segments have one layout in every game, which dm/gfx/nvn/dmsh_abi.h holds for the host and this build (through dmsh_abi.py); nvn_mtl.m fills them the same way at run time.
#   c2 C2_TEX + 8 r: handles bound with nvnCommandBufferBindTexture (combined texture and sampler), slot r. The driver has 32 such slots, but a game may bind higher ones, whose words lie in the
#     image table (Hades II binds slot 34, and no image), so a texture instruction's handle anywhere below the separate texture table names a combined slot. In the image
#     table that slot reads the image when one is bound there (nvn_mtl.m tex_slot_h): a size query of the image a compute shader writes (Unreal's GetDimensions on a RWTexture3D),
#     whose type the translator takes from the shader's surface instructions on that handle (dmsh_xlate ImageDims)
#   c2 C2_IMG + 8 r: images (nvnCommandBufferBindImage), slot r < C2_IMG_SLOTS
#   c2 C2_SEPTEX + 8 r: separate textures (nvnCommandBufferBindSeparateTexture), reported as slot SEPTEX_SLOT0 + r, where the host binds them (hle_nvn.c, NVN_SEPTEX_SLOT0)
#   c2 C2_SAMP + 8 r: separate samplers (nvnCommandBufferBindSeparateSampler), slot r < C2_SEP_SLOTS
#   c0 base + 0x10 r: storage buffer r (64-bit address, 32-bit size), base C0_SSBO_<stage> (the hull stage's base was never seen)
TEX_BASE, IMG_BASE, IMG_SLOTS, SEPTEX_BASE, SEPTEX_SLOT0, SAMP_BASE = abi.C2_TEX, abi.C2_IMG, abi.C2_IMG_SLOTS, abi.C2_SEPTEX, abi.SEPTEX_SLOT0, abi.C2_SAMP

SSBO = {'vs': abi.C0_SSBO_VS, 'ds': abi.C0_SSBO_DS, 'cs': abi.C0_SSBO_CS, 'gs': abi.C0_SSBO_GS, 'ps': abi.C0_SSBO_PS, 'ts': abi.C0_SSBO_TS, 'ms': abi.C0_SSBO_MS}

def attributes(src):
    """The vertex attribute declarations, as matches of (type, name, location). Searched only in the lines from the first to the last: from any word of a 220 KB source the pattern costs 9 ms"""
    i, j = src.find('[[attribute('), src.rfind('[[attribute(')
    if i < 0: return []
    end = src.find('\n', j)
    return list(re.finditer(r'(\w+)\s+(\w+)\s*\[\[attribute\((\d+)\)\]\]', src[src.rfind('\n', 0, i) + 1:end if end >= 0 else len(src)]))

def in_word(src, i):   # whether a word character comes just before src[i]
    return i > 0 and (src[i - 1] == '_' or src[i - 1].isalnum())

def has_word(src, text):
    """Whether text, which starts with a word character, is in src with no word character before it: re.search(r'\\b' + text, src) found as text. A pattern that starts with \\b has no literal prefix to skip to"""
    i = src.find(text)
    while i >= 0:
        if not in_word(src, i): return True
        i = src.find(text, i + 1)
    return False

def far_plane(body):
    """Whether a vertex shader's main function draws on the far plane: the last stores to gl_Position.z and .w are one value (a register or the same constant), with no branches,
    no store of the whole position or of a swizzle, and the register defined once. z = w puts every vertex at the viewport's far value, the usual way to draw a sky; the host draws
    these with a depth bias towards that value and depth clamping (nvn_mtl.m draw), because Apple's rasterizer gives such triangles depths up to 2^-23 short of it
    (docs/reference/rendering.md, Depth on the far plane). The GL convention's z' = z/2 + w/2 (vs_depth) is the last store of main0 and keeps z = w, so it is skipped"""
    if re.search(r'\b(if|for|while|switch|do)\b', body) or re.search(r'out\.gl_Position(?:\.[xyzw]{2,})?\s*=[^=]', body): return False
    last = {}
    for m in re.finditer(r'out\.gl_Position\.([zw])\s*=\s*([^;]+);', body):
        v = m.group(2).strip()
        if m.group(1) == 'z' and v == 'fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5)': continue
        last[m.group(1)] = v
    v = last.get('z')
    if not v or v != last.get('w') or v in ('0.0', '-0.0'): return False
    if re.fullmatch(r'_\d+', v): return len(re.findall(r'(?<![\w.])%s\s*=[^=]' % re.escape(v), body)) == 1
    return re.fullmatch(r'-?\d+\.\d*(?:e[+-]?\d+)?', v) is not None

_U32_MASK = (1 << 32) - 1
_I32_SIGN = 1 << 31
def _f32(x):
    v = float(x)
    try: return struct.unpack('<f', struct.pack('<f', v))[0]
    except OverflowError: return math.copysign(math.inf, v)
def _f2i(x): return struct.unpack('<i', struct.pack('<f', _f32(x)))[0]
def _i2f(x): return struct.unpack('<f', struct.pack('<I', int(x) & _U32_MASK))[0]
def _i32(x):
    x = int(x) & _U32_MASK
    return x - (1 << 32) if x & _I32_SIGN else x
def _u32(x): return int(x) & _U32_MASK

def _eval_fs_expr(expr, env, vid, c1=b''):
    expr = expr.strip()
    if expr in env: return env[expr]
    if expr == 'true': return ('b', True)
    if expr == 'false': return ('b', False)
    if expr == 'gl_VertexIndex': return ('u', _u32(vid))
    if expr == '(*spvDescriptorSet0.vp_c0)._m0[100].x': return ('f', 0.0)   # baseVertex (0 when draw first == 0)
    if c1 and expr.startswith('(*spvDescriptorSet0.vp_c1)._m0['):
        rest = expr[len('(*spvDescriptorSet0.vp_c1)._m0['):]
        d, end1 = 1, -1
        for idx, ch in enumerate(rest):
            if ch == '[': d += 1
            elif ch == ']':
                d -= 1
                if d == 0: end1 = idx; break
        if end1 > 0:
            v_expr, tail = rest[:end1], rest[end1 + 1:]
            c_val = None
            if len(tail) == 2 and tail[0] == '.' and tail[1] in 'xyzw':
                c_val = ('i', 'xyzw'.index(tail[1]))
            elif tail.startswith('[') and tail.endswith(']'):
                c_val = _eval_fs_expr(tail[1:-1], env, vid, c1)
            v_val = _eval_fs_expr(v_expr, env, vid, c1)
            if v_val and c_val and v_val[0] != 'f' and c_val[0] != 'f':
                vec, comp = int(v_val[1]), int(c_val[1])
                if 0 <= comp <= 3 and vec >= 0:
                    off = vec * 16 + comp * 4
                    if off + 4 <= len(c1): return ('f', struct.unpack_from('<f', c1, off)[0])
        return None
    if re.fullmatch(r'-?\d+\.\d*(?:e[+-]?\d+)?', expr): return ('f', _f32(float(expr)))
    if re.fullmatch(r'-?\d+u?', expr):
        return ('u', _u32(int(expr[:-1]))) if expr.endswith('u') else ('i', _i32(int(expr)))
    if expr.startswith('(') and expr.endswith(')'):
        d = 0
        for c in expr[:-1]:
            if c == '(': d += 1
            elif c == ')': d -= 1
            if d == 0: break
        else:
            return _eval_fs_expr(expr[1:-1], env, vid, c1)
    # Ternary cond ? a : b (lowest precedence, right-associative).
    d, q_idx = 0, -1
    for i, ch in enumerate(expr):
        if ch == '(': d += 1
        elif ch == ')': d -= 1
        elif d == 0 and ch == '?' and i > 0 and expr[i - 1] == ' ' and i + 1 < len(expr) and expr[i + 1] == ' ':
            q_idx = i; break
    if q_idx > 0:
        d, qd, c_idx = 0, 0, -1
        for i in range(q_idx + 1, len(expr)):
            ch = expr[i]
            if ch == '(': d += 1
            elif ch == ')': d -= 1
            elif d == 0:
                if ch == '?': qd += 1
                elif ch == ':':
                    if qd == 0: c_idx = i; break
                    qd -= 1
        if c_idx > q_idx:
            cond = _eval_fs_expr(expr[:q_idx], env, vid, c1)
            if not cond: return None
            return _eval_fs_expr(expr[q_idx + 1:c_idx] if bool(cond[1]) else expr[c_idx + 1:], env, vid, c1)
    if expr.startswith('~'):
        r = _eval_fs_expr(expr[1:], env, vid, c1)
        if not r or r[0] == 'f': return None
        return (r[0], _i32(~r[1]) if r[0] == 'i' else _u32(~r[1]))
    if expr.startswith('-'):
        r = _eval_fs_expr(expr[1:], env, vid, c1)
        if not r: return None
        return ('f', _f32(-r[1])) if r[0] == 'f' else (r[0], _i32(-r[1]) if r[0] == 'i' else _u32(-r[1]))
    m = re.fullmatch(r'(as_type<float>|as_type<int>|as_type<uint>|float|int|uint)\((.*)\)', expr)
    if m:
        fn, inner = m.group(1), m.group(2)
        d = 0
        for c in inner:
            if c == '(': d += 1
            elif c == ')': d -= 1
            if d < 0: break
        else:
            if d == 0:
                r = _eval_fs_expr(inner, env, vid, c1)
                if not r: return None
                t, v = r
                if fn == 'as_type<float>': return ('f', _i2f(v) if t != 'f' else v)
                if fn == 'as_type<int>': return ('i', _f2i(v) if t == 'f' else _i32(v))
                if fn == 'as_type<uint>': return ('u', _u32(_f2i(v)) if t == 'f' else _u32(v))
                if fn == 'float': return ('f', _f32(float(v)))
                if fn == 'int': return ('i', _i32(int(v))) if (t == 'b' or math.isfinite(v)) else None
                if fn == 'uint': return ('u', _u32(int(v))) if (t == 'b' or math.isfinite(v)) else None
    if expr.startswith('fma(') and expr.endswith(')'):
        args, cur, d = [], [], 0
        for c in expr[4:-1]:
            if c == ',' and d == 0: args.append(''.join(cur)); cur = []
            else:
                if c == '(': d += 1
                elif c == ')': d -= 1
                cur.append(c)
        args.append(''.join(cur))
        if len(args) == 3:
            rs = [_eval_fs_expr(a, env, vid, c1) for a in args]
            if all(rs): return ('f', _f32(rs[0][1] * rs[1][1] + rs[2][1]))
    for ops in (('||',), ('&&',), ('|',), ('^',), ('&',), ('==', '!='), ('<=', '>=', '<', '>'), ('<<', '>>'), ('+', '-'), ('*', '/')):
        d = 0
        for i in range(len(expr) - 1, 0, -1):
            c = expr[i]
            if c == ')': d += 1
            elif c == '(': d -= 1
            elif d == 0:
                for op in ops:
                    if expr[i:i + len(op)] == op and expr[i - 1] == ' ' and i + len(op) < len(expr) and expr[i + len(op)] == ' ':
                        L = _eval_fs_expr(expr[:i], env, vid, c1)
                        R = _eval_fs_expr(expr[i + len(op):], env, vid, c1)
                        if not L or not R: return None
                        a, b = L[1], R[1]
                        if op == '||': return ('b', bool(a) or bool(b))
                        if op == '&&': return ('b', bool(a) and bool(b))
                        if op == '==': return ('b', a == b)
                        if op == '!=': return ('b', a != b)
                        if op == '<': return ('b', a < b)
                        if op == '<=': return ('b', a <= b)
                        if op == '>': return ('b', a > b)
                        if op == '>=': return ('b', a >= b)
                        if L[0] == 'b' or R[0] == 'b': return None
                        t = 'f' if L[0] == 'f' or R[0] == 'f' else L[0]
                        if op == '+': return (t, _f32(a + b) if t == 'f' else (_i32(a + b) if t == 'i' else _u32(a + b)))
                        if op == '-': return (t, _f32(a - b) if t == 'f' else (_i32(a - b) if t == 'i' else _u32(a - b)))
                        if op == '*': return (t, _f32(a * b) if t == 'f' else (_i32(a * b) if t == 'i' else _u32(a * b)))
                        if op == '/':
                            if b == 0: return None
                            return (t, _f32(a / b) if t == 'f' else (_i32(int(a / b)) if t == 'i' else _u32(a // b)))
                        if t == 'f': return None
                        if op == '&': return (t, _i32(a & b) if t == 'i' else _u32(a & b))
                        if op == '|': return (t, _i32(a | b) if t == 'i' else _u32(a | b))
                        if op == '^': return (t, _i32(a ^ b) if t == 'i' else _u32(a ^ b))
                        if op == '<<': return (t, _i32(a << (b & 31)) if t == 'i' else _u32(a << (b & 31)))
                        if op == '>>': return (t, _i32(a >> (b & 31)) if t == 'i' else _u32(_u32(a) >> (b & 31)))
    if expr.startswith('!'):
        r = _eval_fs_expr(expr[1:], env, vid, c1)
        if not r: return None
        return ('b', not bool(r[1]))
    return None

def fullscreen_tri_info(src, c1=b''):
    """Whether a vertex shader's main0 deterministically produces a single clip-space triangle covering [-1, 1]^2 from gl_VertexIndex 0..2 (with baseVertex = 0, optional shader-owned c1
    constant-table lookups, and optional single-UBO float for gl_Position.z; no attributes or branches affecting gl_Position, and no clip distances). Returns (bits, z_ubo) where bits is
    the fs_tri bitmask (bit 0 = proven, bit 1 = CCW in NDC, bit 2 = 0 <= z/w <= 1 for GL main0, bit 3 = 0 <= z/w <= 1 for main0_z) and z_ubo is [slot, off, w, z_remap] or None."""
    if '[[vertex_id]]' not in src or 'clip_distance' in src or 'ClipDistance' in src or 'viewport_array_index' in src or 'render_target_array_index' in src: return 0, None
    m = re.search(r'\bvertex\s+\w+\s+main0\s*\(.*?\)\s*\{', src, re.S)
    if not m: return 0, None
    i, d = m.end(), 1
    while i < len(src) and d > 0:
        if src[i] == '{': d += 1
        elif src[i] == '}': d -= 1
        i += 1
    body = src[m.end():i - 1]
    if body.count('return ') != 1: return 0, None
    pts, z_gl, z_zero, z_modes = [], True, True, []
    for vid in (0, 1, 2):
        env = {'out.gl_Position.x': ('f', 0.0), 'out.gl_Position.y': ('f', 0.0), 'out.gl_Position.z': ('f', 0.0), 'out.gl_Position.w': ('f', 1.0)}
        ubo_env = {}
        z_raw, z_ubo_vid, z_remap_vid, depth = 0.0, None, False, 0
        for line in body.splitlines():
            s = line.strip()
            ob, cb = s.count('{'), s.count('}')
            if depth > 0 or ob or cb:
                for am in re.finditer(r'(\w+(?:\.\w+)*)\s*(?:[+\-*/&|^]|<<|>>)?=', s):
                    env.pop(am.group(1), None); ubo_env.pop(am.group(1), None)
                    if am.group(1) == 'out.gl_Position.z': z_ubo_vid = None
                depth += ob - cb
                continue
            if not s.endswith(';'): continue
            s = s[:-1].strip()
            if s == 'out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5)':
                r = env.get('out.gl_Position.z')
                if r is not None:
                    z_raw = r[1]
                    env['out.gl_Position.z'] = ('f', _f32(z_raw * 0.5 + env['out.gl_Position.w'][1] * 0.5))
                    z_ubo_vid = None; z_remap_vid = False
                elif z_ubo_vid is not None:
                    z_remap_vid = True
                else:
                    return 0, None
                continue
            am = re.match(r'(?:(?:const\s+)?(?:float|int|uint|bool)\s+)?(out\.gl_Position\.[xyzw]|_\w+)\s*=\s*(.+)', s)
            if not am:
                if 'out.gl_Position' in s and '=' in s and not s.startswith('main0_out'): return 0, None
                continue
            lhs, rhs = am.group(1), am.group(2).strip()
            val = _eval_fs_expr(rhs, env, vid, c1)
            if val is not None:
                env[lhs] = val; ubo_env.pop(lhs, None)
                if lhs == 'out.gl_Position.z': z_raw = val[1]; z_ubo_vid = None; z_remap_vid = False
                continue
            u = ubo_env.get(rhs)
            if u is None:
                um = _POS_UBO_RE.fullmatch(rhs)
                if um:
                    bank, vec = int(um.group(1)), int(um.group(2))
                    comp = 'xyzw'.index(um.group(3)) if um.group(3) else int(um.group(4))
                    off = vec * 16 + comp * 4
                    if 3 <= bank <= 18 and 0 <= off <= 65532: u = (bank - 3, off)
            if u is not None:
                env.pop(lhs, None)
                if lhs == 'out.gl_Position.z': z_ubo_vid = u; z_raw = None; z_remap_vid = False
                elif not lhs.startswith('out.gl_Position'): ubo_env[lhs] = u
                else: return 0, None
            else:
                if lhs.startswith('out.gl_Position'): return 0, None
                env.pop(lhs, None); ubo_env.pop(lhs, None)
        px, py, pz, pw = env.get('out.gl_Position.x'), env.get('out.gl_Position.y'), env.get('out.gl_Position.z'), env.get('out.gl_Position.w')
        if not (px and py and pw) or not all(math.isfinite(v) for v in (px[1], py[1], pw[1])) or pw[1] <= 0.0: return 0, None
        w = pw[1]
        x, y = px[1] / w, py[1] / w
        if not (math.isfinite(x) and math.isfinite(y)): return 0, None
        pts.append((x, y))
        if pz is not None and z_raw is not None:
            if not (math.isfinite(pz[1]) and math.isfinite(z_raw)): return 0, None
            if not (0.0 <= pz[1] / w <= 1.0): z_gl = False
            if not (0.0 <= z_raw / w <= 1.0): z_zero = False
            z_modes.append(('const',))
        elif z_ubo_vid is not None:
            z_gl = False; z_zero = False
            z_modes.append(('ubo', z_ubo_vid[0], z_ubo_vid[1], w, int(z_remap_vid)))
        else:
            return 0, None
    (x0, y0), (x1, y1), (x2, y2) = pts
    area2 = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
    if not math.isfinite(area2) or abs(area2) < 8.0 - 1e-4: return 0, None
    sgn = 1.0 if area2 > 0 else -1.0
    for cx, cy in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)):
        if min(((x1 - x0) * (cy - y0) - (y1 - y0) * (cx - x0)) * sgn,
               ((x2 - x1) * (cy - y1) - (y2 - y1) * (cx - x1)) * sgn,
               ((x0 - x2) * (cy - y2) - (y0 - y2) * (cx - x2)) * sgn) < -1e-5:
            return 0, None
    if all(zm == ('const',) for zm in z_modes):
        z_ubo = None
    elif z_modes[0][0] == 'ubo' and z_modes[0] == z_modes[1] == z_modes[2]:
        z_ubo = [z_modes[0][1], z_modes[0][2], z_modes[0][3], z_modes[0][4]]
    else:
        return 0, None
    return (1 | (2 if area2 > 0 else 0) | (4 if z_gl else 0) | (8 if z_zero else 0)), z_ubo

def fullscreen_tri(src, c1=b''):
    return fullscreen_tri_info(src, c1)[0]

_POS_FLOAT_RE = re.compile(r'-?\d+\.\d*(?:e[+-]?\d+)?f?')
_POS_ATTR_RE = re.compile(r'in\.(\w+)(?:\.([xyzw]))?')
_POS_UBO_RE = re.compile(r'\(\*spvDescriptorSet0\.vp_c(\d+)\)\._m0\[(\d+)\](?:\.([xyzw])|\[([0-3])\])')

def _parse_pos_expr(expr, env, attrs):
    expr = expr.strip()
    if expr in env: return env[expr]
    if _POS_FLOAT_RE.fullmatch(expr): return ('const', _f32(float(expr.rstrip('f'))))
    m = _POS_ATTR_RE.fullmatch(expr)
    if m and m.group(1) in attrs:
        loc, ty = attrs[m.group(1)]
        if m.group(2) is not None: return ('attr', loc, 'xyzw'.index(m.group(2)))
        if ty == 'float': return ('attr', loc, 0)
        return None
    m = _POS_UBO_RE.fullmatch(expr)
    if m:
        bank, vec = int(m.group(1)), int(m.group(2))
        comp = 'xyzw'.index(m.group(3)) if m.group(3) else int(m.group(4))
        off = vec * 16 + comp * 4
        if 3 <= bank <= 18 and 0 <= off <= 65532: return ('ubo', bank - 3, off)
        return None
    if expr.startswith('(') and expr.endswith(')'):
        d = 0
        for c in expr[:-1]:
            if c == '(': d += 1
            elif c == ')': d -= 1
            if d == 0: break
        else:
            return _parse_pos_expr(expr[1:-1], env, attrs)
    for ops in (('+', '-'), ('*',)):
        d = 0
        for i in range(len(expr) - 1, 0, -1):
            c = expr[i]
            if c == ')': d += 1
            elif c == '(': d -= 1
            elif d == 0 and expr[i] in ops and expr[i - 1] == ' ' and i + 1 < len(expr) and expr[i + 1] == ' ':
                L = _parse_pos_expr(expr[:i], env, attrs)
                R = _parse_pos_expr(expr[i + 1:], env, attrs)
                if not L or not R: return None
                op = expr[i]
                if L[0] == 'const' and R[0] == 'const':
                    return ('const', _f32(L[1] + R[1] if op == '+' else L[1] - R[1] if op == '-' else L[1] * R[1]))
                if op == '+' and L == ('const', 0.0): return R
                if op in ('+', '-') and R == ('const', 0.0): return L
                if op == '*' and L == ('const', 1.0): return R
                if op == '*' and R == ('const', 1.0): return L
                return (op, L, R)
    if expr.startswith('-'):
        inner = _parse_pos_expr(expr[1:], env, attrs)
        if not inner: return None
        if inner[0] == 'const': return ('const', _f32(-inner[1]))
        if inner[0] == 'neg': return inner[1]
        return ('neg', inner)
    if expr.startswith('fma(') and expr.endswith(')'):
        args, cur, d = [], [], 0
        for c in expr[4:-1]:
            if c == ',' and d == 0: args.append(''.join(cur)); cur = []
            else:
                if c == '(': d += 1
                elif c == ')': d -= 1
                cur.append(c)
        args.append(''.join(cur))
        if len(args) == 3:
            rs = [_parse_pos_expr(a, env, attrs) for a in args]
            if all(rs):
                if all(r[0] == 'const' for r in rs): return ('const', _f32(rs[0][1] * rs[1][1] + rs[2][1]))
                return ('fma', rs[0], rs[1], rs[2])
    return None

def _pos_expr_attrs(node, out):
    if node[0] == 'attr': out.add(node[1])
    elif node[0] == 'neg': _pos_expr_attrs(node[1], out)
    elif node[0] in ('+', '-', '*'): _pos_expr_attrs(node[1], out); _pos_expr_attrs(node[2], out)
    elif node[0] == 'fma': _pos_expr_attrs(node[1], out); _pos_expr_attrs(node[2], out); _pos_expr_attrs(node[3], out)

def _compile_pos_rpn(node, ops, depth):
    if len(ops) >= 16: return None
    tag = node[0]
    if tag == 'const':
        if depth + 1 > 8 or not math.isfinite(node[1]): return None
        ops.append(['c', node[1]]); return depth + 1
    if tag == 'attr':
        if depth + 1 > 8: return None
        ops.append(['a', node[2]]); return depth + 1
    if tag == 'ubo':
        if depth + 1 > 8: return None
        ops.append(['u', node[1], node[2]]); return depth + 1
    if tag == 'neg':
        d = _compile_pos_rpn(node[1], ops, depth)
        if d is None or len(ops) >= 16: return None
        ops.append(['n']); return d
    if tag in ('+', '-', '*'):
        d = _compile_pos_rpn(node[1], ops, depth)
        if d is None: return None
        d = _compile_pos_rpn(node[2], ops, d)
        if d is None or len(ops) >= 16: return None
        ops.append([tag]); return d - 1
    if tag == 'fma':
        d = _compile_pos_rpn(node[1], ops, depth)
        if d is None: return None
        d = _compile_pos_rpn(node[2], ops, d)
        if d is None: return None
        d = _compile_pos_rpn(node[3], ops, d)
        if d is None or len(ops) >= 16: return None
        ops.append(['f']); return d - 2
    return None

def pos_expr(src):
    """Compact symbolic RPN for gl_Position.{x,y,z,w} when a vertex shader's main0 computes clip position purely from one float stage_in attribute, constants, and vertex UBOs
    (no branches affecting gl_Position, no clip distances). Used by nvn_mtl.m pass_first_draw_cover_mask to prove fullscreen coverage for stage-in/indexed post-processing passes
    (e.g. Unreal Engine's FScreenRectangleVertexShader / FScreenPassVS)."""
    if 'clip_distance' in src or 'ClipDistance' in src: return None
    m = re.search(r'\bvertex\s+\w+\s+main0\s*\(.*?\)\s*\{', src, re.S)
    if not m: return None
    i, d = m.end(), 1
    while i < len(src) and d > 0:
        if src[i] == '{': d += 1
        elif src[i] == '}': d -= 1
        i += 1
    body = src[m.end():i - 1]
    if not body.rstrip().endswith('return out;'): return None
    lines = [l.strip() for l in body.splitlines() if l.strip()]
    if not lines or any('return ' in l and l != 'return out;' for l in lines): return None
    attrs = {am.group(2): (int(am.group(3)), am.group(1)) for am in attributes(src) if am.group(1).startswith('float') and int(am.group(3)) < 16}
    if not attrs: return None
    env = {'out.gl_Position.x': ('const', 0.0), 'out.gl_Position.y': ('const', 0.0), 'out.gl_Position.z': ('const', 0.0), 'out.gl_Position.w': ('const', 1.0)}
    z_remap, depth, blk_z_remap = 0, 0, 0
    ret_snaps = []
    Z_REMAP_STMT = 'out.gl_Position.z = fma(out.gl_Position.z, 0.5, out.gl_Position.w * 0.5);'
    for idx, s in enumerate(lines):
        ob, cb = s.count('{'), s.count('}')
        if depth > 0 or ob or cb:
            if s == Z_REMAP_STMT:
                # Inside a branch, allow the canonical z_remap only once and immediately before `return out;` so it cannot fall through or apply twice.
                if z_remap or idx + 1 >= len(lines) or lines[idx + 1] != 'return out;': return None
                blk_z_remap = 1
                continue
            if s == 'return out;':
                snap = (env.get('out.gl_Position.x'), env.get('out.gl_Position.y'), env.get('out.gl_Position.z'), env.get('out.gl_Position.w'), 1 if (z_remap or blk_z_remap) else 0)
                if not all(snap[:4]): return None
                ret_snaps.append(snap)
                blk_z_remap = 0
                continue
            if 'out.gl_Position' in s and '=' in s: return None
            for am in re.finditer(r'(\w+(?:\.\w+)*)\s*(?:[+\-*/&|^]|<<|>>)?=', s): env.pop(am.group(1), None)
            depth += ob - cb
            if depth == 0: blk_z_remap = 0
            continue
        if s == 'return out;':
            snap = (env.get('out.gl_Position.x'), env.get('out.gl_Position.y'), env.get('out.gl_Position.z'), env.get('out.gl_Position.w'), z_remap)
            if not all(snap[:4]): return None
            ret_snaps.append(snap)
            continue
        if not s.endswith(';'): continue
        s = s[:-1].strip()
        if s == Z_REMAP_STMT[:-1]:
            z_remap = 1
            continue
        am = re.match(r'(?:(?:const\s+)?float\s+)?(out\.gl_Position\.[xyzw]|_\w+)\s*=\s*(.+)', s)
        if not am:
            if 'out.gl_Position' in s and '=' in s and not s.startswith('main0_out'): return None
            continue
        lhs, rhs = am.group(1), am.group(2)
        node = _parse_pos_expr(rhs, env, attrs)
        if node is None:
            if lhs.startswith('out.gl_Position'): return None
            env.pop(lhs, None)
        else:
            env[lhs] = node
            if lhs == 'out.gl_Position.z': z_remap = 0
    if not ret_snaps or any(snap != ret_snaps[0] for snap in ret_snaps[1:]): return None
    comps = list(ret_snaps[0][:4])
    z_remap = ret_snaps[0][4]
    used_attrs = set()
    for node in comps: _pos_expr_attrs(node, used_attrs)
    if len(used_attrs) != 1: return None
    attr_loc = next(iter(used_attrs))
    compiled = []
    for node in comps:
        ops = []
        if _compile_pos_rpn(node, ops, 0) != 1: return None
        compiled.append(ops)
    return {'attr': attr_loc, 'z_remap': z_remap, 'ops': compiled}

def raster_facts(stage, src, c1=b''):
    """Static facts needed for the runtime proof that the load can be skipped (full-coverage first draw) (nvn_mtl.m first_draw_covers):
        Vertex: whether position x / y / z are taken unchanged from the .x / .y / .z of one and the same vertex attribute (w is the constant 1 or the same attribute's .w), with no branches and no clip distances in the main function - if so, pos_attr = attribute slot;
        Fragment: whether it may discard (discard_fragment), whether it writes sample_mask, and which color indices it writes. Anything unrecognized is treated as "unprovable" (pos_attr = -1 / discard = 1).
        Also, not for that proof: whether a fragment shader reads the primitive ID, which a specialized Metal 4 pipeline does not give it (nvn_mtl.m pso_build_ex), and a vertex shader's
        clip → screen varyings (screen, dmsh_fetch.py screen_varyings), the vertex side of the same-pixel proof for a projective sample's tile read (nvn_mtl.m fb_tile_plan), and whether it
        draws on the far plane (far, far_plane)"""
    if stage == 'ps':
        out = re.search(r'struct main0_out\s*\{(.*?)\};', src, re.S)
        mem = out.group(1) if out else ''
        return {'discard': int('discard_fragment' in src), 'sample_mask': int('sample_mask' in mem), 'primitive_id': int('[[primitive_id]]' in src),
                'early_z': int(bool(re.search(r'^\s*\[\[\s*early_fragment_tests\s*\]\]\s+fragment\b', src, re.M))),
                'writes_depth': int(bool(re.search(r'\[\[\s*depth\(', src))),
                'colors': sorted({int(x) for x in re.findall(r'\[\[color\((\d+)\)\]\]', mem)}),
                # the colour outputs main0 declares float, unsigned and signed (bitmaps): a pipeline whose target takes another class takes the typed-output entry point (nvn_mtl.m pso_desc)
                **{k: sum(1 << int(c) for ty, c in re.findall(r'^\s*(\w+)\s+\w+\s*\[\[color\((\d+)\)[^\]]*\]\];', mem, re.M) if ty.startswith(p))
                   for k, p in (('float_colors', ('float', 'half')), ('uint_colors', ('uint',)), ('sint_colors', ('int',)))}}
    if stage != 'vs': return {}
    scr: dict[str, object] = {'screen': dmsh_fetch.screen_varyings(src)}   # clip → screen varyings (dmsh_fetch.py): the vertex side of a projective sample's tile read
    ft, ft_z_ubo = fullscreen_tri_info(src, c1)
    if ft:
        scr['fs_tri'] = ft
        if ft_z_ubo is not None: scr['fs_tri_z_ubo'] = ft_z_ubo
    pe = pos_expr(src)
    if pe: scr['pos_expr'] = pe
    body = re.search(r'\bvertex\s+\w+\s+\w+\s*\(.*?\)\s*\{(.*)\}\s*$', src, re.S)   # the main function is the last function in the file
    if body and far_plane(body.group(1)): scr['far'] = 1
    if not body or re.search(r'\b(if|for|while|switch|do)\b|clip_distance|ClipDistance', body.group(1)): return {'pos_attr': -1, **scr}
    b = body.group(1)
    attr = {m.group(2): int(m.group(3)) for m in attributes(src)}
    var = {m.group(1): (m.group(2), m.group(3)) for m in re.finditer(r'float\s+(_\w+)\s*=\s*in\.(\w+)\.([xyzw]);', b)}
    last = {}
    for m in re.finditer(r'out\.gl_Position\.([xyzw])\s*=\s*([^;]+);', b): last[m.group(1)] = m.group(2).strip()
    src_of = {c: var.get(v) for c, v in last.items()}
    m0 = src_of.get('x')
    if not m0 or m0[0] not in attr or any(src_of.get(c) != (m0[0], c) for c in 'xyz'): return {'pos_attr': -1, **scr}
    if last.get('w') == '1.0': w = 'one'
    elif src_of.get('w') == (m0[0], 'w'): w = 'attr'
    else: return {'pos_attr': -1, **scr}
    # uv pass-through (used for the "this-pixel addressing" proof in merge B step 2): the .x / .y of interpolated output locn K are taken unchanged from the .x / .y of vertex attribute A → uv_from_attr[K] = A
    ost = re.search(r'struct main0_out\s*\{(.*?)\};', src, re.S)
    locn = {m.group(1): int(m.group(2)) for m in re.finditer(r'(m_\d+) \[\[user\(locn(\d+)\)\]\]', ost.group(1) if ost else '')}
    olast = {}
    for m in re.finditer(r'out\.(m_\d+)\.([xyzw])\s*=\s*([^;]+);', b): olast[(m.group(1), m.group(2))] = m.group(3).strip()
    uv, aff = {}, {}
    for mem, k in locn.items():
        sx, sy = var.get(olast.get((mem, 'x'), '')), var.get(olast.get((mem, 'y'), ''))
        if sx and sy and sx[0] == sy[0] and sx[0] in attr and sx[1] == 'x' and sy[1] == 'y': uv[str(k)] = attr[sx[0]]; continue
        # Affine: component = fma(attribute component, uniform[slot].vector[i].component, uniform[slot].vector[j].component) (vp_cN is uniform slot N − 3)
        def fm(v_):
            m = re.search(r'float %s = fma\((_\w+), \(\*spvDescriptorSet0\.vp_c(\d+)\)\._m0\[(\d+)\]\.([xyzw]), \(\*spvDescriptorSet0\.vp_c(\d+)\)\._m0\[(\d+)\]\.([xyzw])\);' % re.escape(v_), b)
            if not m or m.group(1) not in var: return None
            return var[m.group(1)], [int(m.group(2)) - 3, int(m.group(3)), 'xyzw'.index(m.group(4))], [int(m.group(5)) - 3, int(m.group(6)), 'xyzw'.index(m.group(7))]
        fx, fy = fm(olast.get((mem, 'x'), '')), fm(olast.get((mem, 'y'), ''))
        if fx and fy and fx[0][0] == fy[0][0] and fx[0][0] in attr and fx[0][1] == 'x' and fy[0][1] == 'y' and min(fx[1][0], fx[2][0], fy[1][0], fy[2][0]) >= 0:
            aff[str(k)] = {'attr': attr[fx[0][0]], 'sx': fx[1], 'ox': fx[2], 'sy': fy[1], 'oy': fy[2]}
    return {'pos_attr': attr[m0[0]], 'pos_w': w, 'uv_from_attr': uv, 'uv_affine': aff, **scr}

def decode_tex(name):
    """fp_t_cb{slots}_{handle} / fp_t_tcb_{handle}: texture slot, sampler slot (Ryujinx TextureHandle encoding; c[2] handle table). Handle type 3 (SeparateConstantSamplerHandle) carries a constant
    sampler ID instead of a second offset, so only the first offset can name the texture (const_sampler gives the ID)"""
    m = re.match(r'[a-z]+_[ti]\w*?_(?:cb(\d+)|tcb)_([0-9A-F]+)', name)
    if not m: return None
    slots = int(m.group(1)) if m.group(1) else -1; h = int(m.group(2), 16)
    tb = (slots & 0xffff) if slots >= 0 else 2; sb = ((slots >> 16) - 1) if slots >= 0 and (slots >> 16) else tb
    o0, o1, ty = h & 0x3fff, (h >> 14) & 0x3fff, h >> 28
    def slot(word, base, cb): return (word * 4 - base) // abi.C2_ROW if cb == 2 and word * 4 >= base and (word * 4 - base) % abi.C2_ROW == 0 else None
    words = [o0] + ([o1] if ty else [])
    if re.match(r'[a-z]+_i', name):   # image
        return next((slot(x, IMG_BASE, tb) for x in words if IMG_BASE <= x * 4 < IMG_BASE + abi.C2_ROW * IMG_SLOTS and slot(x, IMG_BASE, tb) is not None), None), None, ty
    tw = [o0] if ty in (2, 3) else words
    t = next((slot(x, TEX_BASE, tb) for x in tw if slot(x, TEX_BASE, tb) is not None and x * 4 < SEPTEX_BASE), None)
    if t is None: t = next((SEPTEX_SLOT0 + slot(x, SEPTEX_BASE, tb) for x in tw if slot(x, SEPTEX_BASE, tb) is not None and x * 4 < SAMP_BASE), None)
    s = next((slot(x, SAMP_BASE, sb) for x in words if x * 4 >= SAMP_BASE and slot(x, SAMP_BASE, sb) is not None), None) if ty != 3 else None
    return t, s, ty

def const_sampler(name):
    """The constant sampler ID of a type-3 handle (fp_t_cb65538_3041005C: the texture handle at c2 word 0x5C ORed with sampler 0x104), or None"""
    m = re.match(r'[a-z]+_t\w*?_(?:cb(\d+)|tcb)_([0-9A-F]+)', name)
    if not m: return None
    h = int(m.group(2), 16)
    return (h >> 14) & 0x3fff if h >> 28 == 3 else None

def decode_ubo_tex(name):
    """Bindless texture: the handle is written by the game into its own uniform buffer (fp_t_cb7_2A = c[7] word 0x2A). Returns (texture: (uniform slot, byte offset), sampler: (slot, offset));
    handle type 0 = combined handle (one 32-bit word: low 20 bits texture ID, high 12 bits sampler ID), 1 = the sampler handle is in another word (its slot is the high 16 bits of slots − 1). This game's whole library uses only type 0 (1850 shaders)
    Type 3: the sampler is a constant ID (Monster Hunter Rise: a texture handle at c[5] word 0x28 with sampler 0x104); the sampler part is then ('id', ID).
    Type 1 with the sampler word in the driver table: the texture handles are the game's, one separate sampler the shader's own (Kirby Air Riders: array<depth2d<float>, 32> fp_t2ds_cb196614_10570000, c[6] and the
    word at c2 byte 0x570, about 5,700 pixel and compute shaders, its shadows and lights); the sampler part is then ('c2', byte offset)"""
    m = re.match(r'[a-z]+_t\w*?_cb(\d+)_([0-9A-F]+)', name)
    if not m: return None
    slots, h = int(m.group(1)), int(m.group(2), 16)
    tb = slots & 0xffff; sb = (slots >> 16) - 1 if slots >> 16 else tb
    o0, o1, ty = h & 0x3fff, (h >> 14) & 0x3fff, h >> 28
    if not 3 <= tb <= 16 or ty not in (0, 1, 3) or (ty == 1 and sb != 2 and not 3 <= sb <= 16): return None
    return (tb - 3, o0 * 4), (('id', o1) if ty == 3 else ('c2', o1 * 4) if ty and sb == 2 else (sb - 3, o1 * 4) if ty else (tb - 3, o0 * 4))

def decode_ubo_samp_id(name):
    """Scalar handle type 2 (Ryujinx's SeparateSamplerId): texture word OR (sampler ID << 20).

    Return the texture's (uniform slot, byte offset), or None for a texture in c2,
    followed by the sampler ID's (uniform slot, byte offset).
    """
    m = re.fullmatch(r'[a-z]+_t\w*?_cb(\d+)_([0-9A-F]+)', name)
    if not m: return None
    slots, h = int(m.group(1)), int(m.group(2), 16)
    tb, sb = slots & 0xffff, (slots >> 16) - 1
    if h >> 28 != 2 or not 2 <= tb <= 16 or not 3 <= sb <= 16: return None
    texture = (tb - 3, (h & 0x3fff) * 4) if tb != 2 else None
    return texture, (sb - 3, ((h >> 14) & 0x3fff) * 4)

def decode_ubo_img(name):
    """An image whose handle the game keeps in its own uniform buffer (<stage>_i_cb<n>_<word>_<format>: Unreal Engine 5.4 on the Switch 2 keeps every image in c[3]). Returns (uniform slot, byte offset)"""
    m = re.match(r'[a-z]+_i\w*?_cb(\d+)_([0-9A-F]+)', name)
    return (int(m.group(1)) - 3, int(m.group(2), 16) * 4) if m and 3 <= int(m.group(1)) <= 16 else None

def decode_push_img(name):
    """An image whose handle the game pushed into NVN2 push constants (<stage>_i_cb24_<word>_<format>: Capcom RE Engine Switch 2 compute shaders). Returns byte offset in c[24]"""
    m = re.match(r'[a-z]+_i\w*?_cb(\d+)_([0-9A-F]+)', name)
    if not m or int(m.group(1)) != abi.PUSH_BANK: return None
    off = int(m.group(2), 16) * 4
    return off if off + 4 <= abi.PUSH_BLOCKS * abi.PUSH_SIZE else None

def buffer_image_bias(name, res):
    """A buffer image's or buffer texture's index in the offset table (dmsh_abi.h DMSH_TBIAS_BANK), which the translator gives it as "tbx" (TranslationFlags.MetalBufferImageBias),
    found by the constant buffer slot and the handle its name carries (<stage>_i_cb<slots>_<handle>_<format> for an image, <stage>_t_cb<slots>_<handle> for a texture, <stage>_tb_...
    for an array of buffer textures, _tcb_<handle> for a handle in no constant buffer) in the translator's images or textures; None for any other binding. An array's is its first
    element's, the rest following it"""
    m = re.match(r'[a-z]+_([ti])[a-z0-9]*_(?:cb(\d+)|tcb)_([0-9A-F]+)(?:_|$)', name)
    if not m: return None
    slots, h = int(m.group(2)) if m.group(2) else None, int(m.group(3), 16)
    return next((i['tbx'] for i in res.get('images' if m.group(1) == 'i' else 'textures', ()) if 'tbx' in i and i['handle'] == h and (i['cbuf_slot'] == slots if slots is not None else i['cbuf_slot'] < 0)), None)

def buffer_bias_entries(res):
    """The offset table's length in entries, as the translator declares it (uint4 data[], ResourceManager.GetBufferImageBiasBinding): every entry given out, an array's one per element"""
    n = max((i['tbx'] + max(i.get('array', 1), 1) * (2 if i.get('row_bias') else 1) for k in ('textures', 'images') for i in res.get(k, ()) if 'tbx' in i), default=0)
    return (n + 3) // 4 * 4

def c2_array(name, ty):
    """An array of handles in the driver table c2 that the shader indexes at run time (Ryujinx's texture array from a buffer, here bank 2: <stage>_t<type>_cb<slots>_<handle>, declared
    array<element, n>, one element per c2 handle word; the index is the handle's byte offset ÷ 8). Luigi's Mansion 3: 586 pixel shaders sample their shadow cascades from
    array<texture2d_array<float>, n> fp_t2das_cb2_0, the index (0x80 + a cascade offset) ÷ 8. Handle type 1 ORs one fixed separate sampler word into every element's handle:
    EA SPORTS FC 27's lights, fp_t2d_cb196610_10570000 (texture words from c2 byte 0, the sampler word at c2 byte 0x570), indexed by separate texture i at element 45 + i.
    → (the c2 byte offset of element 0 (element k = the handle at that offset + 8k), the c2 byte offset of the sampler word or None), or None"""
    m = re.fullmatch(r'[a-z]+_t\w*?_cb(\d+)_([0-9A-F]+)', name[:-5] if name.endswith('Smplr') else name)
    if not m or not ty.startswith('array<'): return None
    slots, h = int(m.group(1)), int(m.group(2), 16)
    if h >> 28 == 0 and slots == 2: return (h & 0x3fff) * 4, None
    if h >> 28 == 1 and slots & 0xffff == 2 and (slots >> 16) - 1 == 2: return (h & 0x3fff) * 4, ((h >> 14) & 0x3fff) * 4
    return None

def pool_fallback(name):
    """Ryujinx's array for a handle it traced to no slot: <stage>_<t|s|i...>_cb0_40000000, an image's with a trailing format suffix (cp_i3d_cb0_40000000_)"""
    return re.fullmatch(r'\w+?_cb0_4000000[01](?:_\w*)?', name) is not None


def c2_slot_array(name, ty, res):
    """A non-pooled fallback array (<stage>_<tb|s>_cb0_40000000, array<element, n> with n <= 32) whose handle the translator proved comes solely from c2's tables within slots 0..31
    (BindlessElimination.IsC2SlotHandle → Program.cs c2_slots). Returns KIND_SAMP_C2D or KIND_TEX_C2D, or None when unproven."""
    if not name.endswith('_cb0_40000000'): return None
    m = re.fullmatch(r'array<(.+), (\d+)>', ty)
    if not m: return None
    el, n = m.group(1), int(m.group(2))
    if not 1 <= n <= 32: return None
    if el == 'sampler': want_samp = True
    elif el.startswith('texture_buffer'): want_samp = False
    else: return None
    if any(t.get('cbuf_slot') == 0 and t.get('handle') == 0x40000000 and t.get('array') == n and t.get('c2_slots') is True and ((t.get('type') == 0) == want_samp)
           for t in res.get('textures', ())):
        return abi.KIND_SAMP_C2D if want_samp else abi.KIND_TEX_C2D
    return None

def pool_row_fetch(name):
    return name.endswith('_cb0_40000001')

def pool_image(name):
    """Whether a pool binding name is a storage image (<stage>_i...; matching reflect()'s image prefix rule), read-only or writable"""
    return re.match(r'[a-z]+_i', name) is not None

def pool_index_end(src, start, name):
    depth = 1
    for i in range(start, len(src)):
        depth += (src[i] == '[') - (src[i] == ']')
        if not depth: return i + 1
    raise ValueError(f'{name}: unbalanced pool index')

POOL_MIN = 33   # arrays at least this long are pools: Program.cs sizes Ryujinx's handle fallback by the pools, the vendored BindlessElimination keeps 32-entry slot arrays (NvnSlotArrayLength)

# The test is a plain load: an atomic one, even relaxed, goes to the shared cache every time, and the reads of a pass name a few IDs, so its pixels queue on the same word.
# A 1536x864 pass of 16 marks a pixel over 16 IDs: 2.60 ms atomic, 0.34 plain, 0.18 with no mark (Apple M6). A stale 0 costs an OR that changes nothing; a bit only goes
# from 0 to 1 while a submission runs, as the host clears one (pool_seen_clear) only for an ID registered anew, which work committed after it reads.
# Specializing dm_pool_mark_off = true (DMSH_POOL_MARK_FC, nvn_mtl.m FN_OFF_POOL_MARK) compiles out the bitmap read and atomic store when no deferred/evicted/stand-in entries
# or usage probe need marks, restoring Apple Silicon TBDR hidden surface removal and hardware early-Z rejection on fragment shaders and removing the mark load in every stage.
POOL_MARK = f"""constant bool dm_pool_mark_off [[function_constant({abi.POOL_MARK_FC})]];
template<typename P> static inline __attribute__((always_inline)) uint dm_pool_mark(constant P* p, uint i)
{{
    if (!is_function_constant_defined(dm_pool_mark_off) || !dm_pool_mark_off) {{
        device uint* w = reinterpret_cast<device uint*>(p->seen) + (i >> 5);
        uint b = 1u << (i & 31u);
        if (!(*w & b)) atomic_fetch_or_explicit(reinterpret_cast<device atomic_uint*>(w), b, memory_order_relaxed);
    }}
    return i;
}}

"""

def _buffer_pool_operation(src, start, base, index, row_fetch=False):
    call = re.match(r'\.(read|write|get_width|atomic_\w+)\(', src[start:])
    if not call: raise ValueError(f'{base}: unsupported BUFFER table operation')
    first, depth, split = start + call.end(), 1, []
    end = first
    while depth:
        if end >= len(src): raise ValueError(f'{base}: unbalanced BUFFER operation')
        c = src[end]
        if c == ',' and depth == 1: split.append(end)
        depth += {'(': 1, ')': -1, '[': 1, ']': -1, '{': 1, '}': -1}.get(c, 0); end += 1
    if row_fetch:
        if call[1] != 'read' or len(split) != 1:
            raise ValueError(f'{base}: expected a wrapped 1D fetch')
        out = f'dm_pool_read_1d({base}, {index}, {src[first:end - 1]})'
    elif call[1] == 'read':
        out = f'dm_buffer_read({base}, {index}, {src[first:end - 1]})'
    elif call[1] == 'get_width':
        out = f'dm_buffer_width({base}, {index})'
    elif call[1].startswith('atomic_'):   # a texture atomic (MSL 3.1): its first argument is the coordinate, moved by the element's lead as a read's or a write's is
        if not split: raise ValueError(f'{base}: unsupported BUFFER atomic arguments')
        coord, rest = src[first:split[0]].strip(), src[split[0] + 1:end - 1].strip()
        out = f'(&{base}->e[0])[{index}].{call[1]}(dm_buffer_coord({base}, {index}, {coord}), {rest})'
    else:
        if len(split) != 1: raise ValueError(f'{base}: unsupported BUFFER write arguments')
        val, coord = src[first:split[0]].strip(), src[split[0] + 1:end - 1].strip()
        out = f'dm_buffer_write({base}, {index}, {val}, {coord})'
    return end, out


_NEXT_CHAR = re.compile(r'\s*(.)')
_OPEN_BRACKET = re.compile(r'\s*\[')


def _member_prefix(code, at):
    """Where the `a.b.` before code[at] begins: what re.search(r'([\\w.]+)\\.$', code[:at]) found, without scanning
    the whole prefix for each use (quadratic on large ray-tracing MSL); at when there is none."""
    if at < 2 or code[at - 1] != '.':
        return at
    start = at - 1
    while start and (code[start - 1] == '.' or code[start - 1] == '_' or code[start - 1].isalnum()):
        start -= 1
    return start if start < at - 1 else at


def _callable_pool_arrays(src, pools):
    """Convert named constant-array-reference parameters to the existing pool ABI.

    Whole pools may only be forwarded unchanged to matching defined parameters.
    Other aliases, casts, pointer escapes and address spaces fail explicitly.
    """
    code = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"',
                  lambda m: ''.join('\n' if c == '\n' else ' ' for c in m.group()), src, flags=re.S)

    def closing(start, left, right):
        depth = 1
        for i in range(start + 1, len(code)):
            depth += (code[i] == left) - (code[i] == right)
            if not depth: return i
        raise ValueError('pool callable: unbalanced delimiters')

    def arguments(start, end, types=False):
        result, first, stack = [], start, []
        pairs = {')': '(', ']': '[', '}': '{', **({'>': '<'} if types else {})}
        for i in range(start, end):
            c = code[i]
            if c in '([{' + ('<' if types else ''): stack.append(c)
            elif c in pairs:
                if not stack or stack.pop() != pairs[c]: raise ValueError('pool callable: unbalanced argument')
            elif c == ',' and not stack:
                result.append((first, i)); first = i + 1
        if stack: raise ValueError('pool callable: unbalanced argument')
        if code[first:end].strip(): result.append((first, end))
        return result

    calls, definitions = [], {}
    for match in re.finditer(r'\b(\w+)\s*\(', code):
        if match.group(1) in ('if', 'for', 'while', 'switch', 'sizeof', 'alignof'): continue
        end = closing(match.end() - 1, '(', ')')
        following = _NEXT_CHAR.match(code, end + 1)
        definition = following is not None and following.group(1) == '{'
        args = arguments(match.end(), end, types=definition)
        call = {'name': match.group(1), 'args': args}
        if definition and following is not None:
            call['body'] = following.end() - 1
            call['body_end'] = closing(call['body'], '{', '}')
            call['pools'] = {}
            definitions.setdefault(call['name'], []).append(call)
        else: calls.append(call)

    allowed, edits = [], []
    member = re.search(r'struct spvDescriptorSetBuffer0\s*\{(.*?)\};', code, re.S)
    if member is None: raise ValueError('pool callable: missing descriptor definition')
    for name, (element, length, _) in pools.items():
        pattern = r'constant\s+array<(.+),\s*(\d+)>\s*&\s*' + re.escape(name) + r'\s*$'
        for functions in definitions.values():
            for function in functions:
                for index, (start, end) in enumerate(function['args']):
                    text = code[start:end].strip()
                    if not re.search(r'\b' + re.escape(name) + r'\b', text): continue
                    parameter = re.fullmatch(pattern, text)
                    if not parameter or re.sub(r'\s', '', parameter.group(1)) != re.sub(r'\s', '', element) or int(parameter.group(2)) != length:
                        raise ValueError(f'{name}: unsupported callable pool parameter')
                    if start < member.end(): raise ValueError(f'{name}: pool callable precedes its descriptor definition')
                    function['pools'][index] = name
                    allowed.append((start, end))
                    edits.append((start, end, f'constant spvPool_{name}* {name}'))
        for match in re.finditer(r'\b' + re.escape(name) + r'\b', code[member.start():member.end()]):
            allowed.append((member.start() + match.start(), member.start() + match.end()))

    def source_pool(start, end, name):
        text = code[start:end].strip()
        if text != name: return bool(re.fullmatch(r'[\w.]+\.' + re.escape(name), text))
        return any(function['body'] < start < function['body_end'] and name in function['pools'].values()
                   for functions in definitions.values() for function in functions)

    for call in calls:
        for index, (start, end) in enumerate(call['args']):
            for name in pools:
                if not re.fullmatch(r'(?:[\w.]+\.)?' + re.escape(name), code[start:end].strip()): continue
                targets = definitions.get(call['name'], [])
                if len(targets) != 1 or targets[0]['pools'].get(index) != name or len(call['args']) != len(targets[0]['args']) or not source_pool(start, end, name):
                    raise ValueError(f'{name}: unsupported callable pool forwarding')
                allowed.append((start, end))

    for name, (_, _, marked) in pools.items():
        # The ranges allowed so far, sorted, with the furthest end up to each start; this name's own uses add ranges in order
        ranges = sorted(allowed)
        starts = [a for a, _ in ranges]
        reach = list(itertools.accumulate((b for _, b in ranges), max))
        own = -1
        for match in re.finditer(r'\b' + re.escape(name) + r'\b', code):
            at = match.start()
            i = bisect.bisect_right(starts, at) - 1
            if at < own or i >= 0 and reach[i] > at: continue
            start = _member_prefix(code, at)
            end = match.end()
            bracket = _OPEN_BRACKET.match(code, end)
            if not bracket or not source_pool(start, end, name):
                raise ValueError(f'{name}: unsupported callable pool use or alias')
            before = start
            while before and code[before - 1].isspace(): before -= 1
            if before and code[before - 1] == '&':
                raise ValueError(f'{name}: taking a pool element address is unsupported')
            left = bracket.end() - 1
            right = closing(left, '[', ']')
            base = src[start:end]
            index = f'min(uint({src[left + 1:right]}), {base}->n)'
            use = f'dm_pool_mark({base}, {index})' if marked else index
            edits.append((start, right + 1, f'(&{base}->e[0])[{use}]'))
            allowed.append((start, right + 1))
            own = max(own, right + 1)

    edits.sort()
    if any(a[1] > b[0] for a, b in zip(edits, edits[1:])):
        raise ValueError('pool callable: overlapping uses are unsupported')
    pieces, at = [], 0
    for start, end, replacement in edits:
        pieces += (src[at:start], replacement); at = end
    return ''.join(pieces) + src[at:]

BUFFER_POOL_READ = """template<typename P> static inline __attribute__((always_inline)) auto dm_buffer_read(constant P* p, uint i, uint c)
{
    uint b = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(p) + p->bias)[i];
    uint m = c + b;
    return (&p->e[0])[i].read(m < b ? c : m);
}
template<typename P, typename V> static inline __attribute__((always_inline)) void dm_buffer_write(constant P* p, uint i, V v, uint c)
{
    uint b = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(p) + p->bias)[i];
    uint m = c + b;
    (&p->e[0])[i].write(v, m < b ? c : m);
}
template<typename P> static inline __attribute__((always_inline)) uint dm_buffer_coord(constant P* p, uint i, uint c)
{
    uint b = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(p) + p->bias)[i];
    uint m = c + b;
    return m < b ? c : m;
}
template<typename P> static inline __attribute__((always_inline)) uint dm_buffer_width(constant P* p, uint i)
{
    uint b = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(p) + p->bias)[i];
    return (&p->e[0])[i].get_width() - b;
}

"""

ROW_POOL_READ = """template<typename P> static inline __attribute__((always_inline)) auto dm_pool_read_1d(constant P* p, uint i, uint2 xy, uint lod)
{
    constant auto* r = p->rows;
    using R = decltype((&r->e[0])[0].read(xy, lod));
    constant auto* b = p->buffers;
    uint lead = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(b) + b->bias)[i];
    if (lead != uint(-1)) {
        uint c = xy.x | (xy.y << 14);
        return as_type<R>((&b->e[0])[dm_pool_mark(b, i)].read(c <= uint(-1) - lead ? c + lead : uint(-1)));
    }
    constant auto* ub = p->ubuffers;
    lead = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(ub) + ub->bias)[i];
    if (lead != uint(-1)) {
        uint c = xy.x | (xy.y << 14);
        return as_type<R>((&ub->e[0])[dm_pool_mark(ub, i)].read(c <= uint(-1) - lead ? c + lead : uint(-1)));
    }
    constant auto* sb = p->sbuffers;
    lead = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(sb) + sb->bias)[i];
    if (lead != uint(-1)) {
        uint c = xy.x | (xy.y << 14);
        return as_type<R>((&sb->e[0])[dm_pool_mark(sb, i)].read(c <= uint(-1) - lead ? c + lead : uint(-1)));
    }
    return (&r->e[0])[dm_pool_mark(r, i)].read(xy, lod);
}

"""

ROW_POOL_READ_NOINLINE = ROW_POOL_READ.replace(
    'static inline __attribute__((always_inline)) auto dm_pool_read_1d(',
    'static __attribute__((noinline)) auto dm_pool_read_1d(',
    1,
)

_ROW_POOL_READ_HOIST_TMPL = """struct dm_r1d_slot {{ uint i; uint lead; uint kind; }};
template<typename P> static inline __attribute__((always_inline)) dm_r1d_slot dm_r1d_resolve(constant P* p, uint i)
{{
    constant auto* b = p->buffers;
    uint lead = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(b) + b->bias)[i];
    if (lead != uint(-1)) return {{dm_pool_mark(b, i), lead, 0u}};
    constant auto* ub = p->ubuffers;
    lead = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(ub) + ub->bias)[i];
    if (lead != uint(-1)) return {{dm_pool_mark(ub, i), lead, 1u}};
    constant auto* sb = p->sbuffers;
    lead = reinterpret_cast<constant uint*>(reinterpret_cast<constant uchar*>(sb) + sb->bias)[i];
    if (lead != uint(-1)) return {{dm_pool_mark(sb, i), lead, 2u}};
    return {{dm_pool_mark(p->rows, i), 0u, 3u}};
}}
template<typename P> static inline __attribute__((always_inline)) auto dm_r1d_read(constant P* p, dm_r1d_slot s, uint2 xy, uint lod)
{{
    constant auto* r = p->rows;
    using R = decltype((&r->e[0])[0].read(xy, lod));
    if (s.kind == 0u) {{
        uint c = xy.x | (xy.y << 14);
        return as_type<R>((&p->buffers->e[0])[s.i].read(c <= uint(-1) - s.lead ? c + s.lead : uint(-1)));
    }}
    if (s.kind == 1u) {{
        uint c = xy.x | (xy.y << 14);
        return as_type<R>((&p->ubuffers->e[0])[s.i].read(c <= uint(-1) - s.lead ? c + s.lead : uint(-1)));
    }}
    if (s.kind == 2u) {{
        uint c = xy.x | (xy.y << 14);
        return as_type<R>((&p->sbuffers->e[0])[s.i].read(c <= uint(-1) - s.lead ? c + s.lead : uint(-1)));
    }}
    return (&r->e[0])[s.i].read(xy, lod);
}}
template<typename P> {cold_attr} auto dm_r1d_read_cold(constant P* p, dm_r1d_slot s, uint2 xy, uint lod)
{{
    return dm_r1d_read(p, s, xy, lod);
}}
template<typename P> static inline __attribute__((always_inline)) auto dm_r1d_read_buf(constant P* p, dm_r1d_slot s, uint2 xy)
{{
    using R = decltype((&p->rows->e[0])[0].read(xy, 0u));
    uint c = xy.x | (xy.y << 14);
    return as_type<R>((&p->buffers->e[0])[s.i].read(c <= uint(-1) - s.lead ? c + s.lead : uint(-1)));
}}

"""

ROW_POOL_READ_HOIST = _ROW_POOL_READ_HOIST_TMPL.format(cold_attr='static __attribute__((noinline))')
ROW_POOL_READ_HOIST_INLINE = _ROW_POOL_READ_HOIST_TMPL.format(cold_attr='static inline __attribute__((always_inline))')

_R1D_COMMENT = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"', re.S)
_R1D_DO = re.compile(r'\bdo\s*\{')
_R1D_NESTED_LOOP = re.compile(r'\b(?:for|while|do)\b')
_R1D_JUMP = re.compile(r'\b(?:break|return|continue|goto)\b')
_R1D_CALL = re.compile(r'\bdm_pool_read_1d\s*\(')
_R1D_WRITE = re.compile(
    r'\b(?:const\s+)?(?:u?int|u?short|u?char|u?long|bool|float|half|int[234]|uint[234]|float[234]|half[234])\s+([A-Za-z_]\w*)\s*='
    r'|\b([A-Za-z_]\w*)(?:\s*\[[^\]]*\]|\.[xyzwrgba]+)*\s*(?:<<|>>|[-+*/%&|^])?=(?!=)'
    r'|(?:\+\+|--)\s*([A-Za-z_]\w*)'
    r'|\b([A-Za-z_]\w*)\s*(?:\+\+|--)'
    r'|&\s*([A-Za-z_]\w*)'
)
_R1D_LOCAL_DECL = re.compile(r'^(?:u?int)\s+(_\d+)\s*=\s*([^;]+);$')
_R1D_PURE_CALLS = {'as_type', 'int', 'uint', 'min', 'max', 'clamp', 'extract_bits'}
_R1D_NOINLINE_THRESHOLD = 16


def _r1d_strip_helpers(src):
    for h in (POOL_MARK, BUFFER_POOL_READ, ROW_POOL_READ, ROW_POOL_READ_NOINLINE,
              ROW_POOL_READ_HOIST, ROW_POOL_READ_HOIST_INLINE):
        src = src.replace(h, '')
    return src


def _r1d_split_args(text, open_paren):
    """Split balanced call arguments starting at open_paren '(' -> (close_paren, [(start, end), ...]) or (None, None)."""
    depth, i, n = 1, open_paren + 1, len(text)
    args, start = [], open_paren + 1
    while i < n and depth:
        c = text[i]
        if c in '([{': depth += 1
        elif c in ')]}':
            depth -= 1
            if depth == 0:
                args.append((start, i))
                return i, args
        elif c == ',' and depth == 1:
            args.append((start, i))
            start = i + 1
        i += 1
    return None, None


def _r1d_ids(expr):
    """Identifiers in expr that name variables (excluding member names after '.' or '->' and type names in as_type<T>)."""
    cleaned = re.sub(r'\bas_type\s*<\s*\w+\s*>', 'as_type', expr)
    return {m.group(1) for m in re.finditer(r'(?<![.\w])(?<!->)([A-Za-z_]\w*)\b', cleaned)
            if not m.group(1)[0].isdigit() and m.group(1) not in _R1D_PURE_CALLS}


def _r1d_pure_scalar(rhs):
    """True when rhs is a pure scalar integer expression safe to hoist before a loop."""
    if any(ch in rhs for ch in ('[', '*', '.', '=')) or '->' in rhs or '++' in rhs or '--' in rhs:
        return False
    cleaned = re.sub(r'\bas_type\s*<\s*(?:u?int|u?short|u?char|u?long|bool|float|half)\s*>', 'as_type', rhs)
    for m in re.finditer(r'\b([A-Za-z_]\w*)\s*\(', cleaned):
        if m.group(1) not in _R1D_PURE_CALLS:
            return False
    return True


def _r1d_expand_idx(expr, limit_pos, local_defs):
    cur = expr
    for _ in range(16):
        changed = False
        def repl(im):
            nonlocal changed
            v = im.group(0)
            info = local_defs.get(v)
            if info and info[0] <= limit_pos:
                changed = True
                return f'({info[1]})'
            return v
        nxt = re.sub(r'\b_\d+\b', repl, cur)
        cur = nxt
        if not changed: break
    return cur


def _r1d_rewrite_loop(src, loop_start, brace_open, brace_close, loop_end, body_src, calls, matched, fn_name, drop_lod=False):
    out, pos = [], 0
    for idx, sk in matched:
        cs, ce, pool_arg, _, xy_arg, lod_arg = calls[idx]
        out.append(body_src[pos:cs])
        if drop_lod:
            out.append(f'{fn_name}({pool_arg}, _dm_r1d_{sk}, {xy_arg})')
        else:
            out.append(f'{fn_name}({pool_arg}, _dm_r1d_{sk}, {xy_arg}, {lod_arg})')
        pos = ce
    out.append(body_src[pos:])
    return src[loop_start:brace_open + 1] + ''.join(out) + src[brace_close:loop_end]


def hoist_pool_read_1d(src, stage='cs'):
    """Hoist loop-invariant dm_pool_read_1d(pool, idx, ...) slot resolutions out of innermost `do { ... } while (...);` loops.

    Each inlined dm_pool_read_1d loads three pool pointers, up to three bias words, and executes up to four dm_pool_mark calls
    and four texture reads. In hot loops that fetch many elements from 1-2 loop-invariant texture handles (e.g. UE4 GI
    ray-triangle loops: 10 reads/iter from 2 handles), resolving `dm_r1d_slot` once before `do` removes bias loads and
    dm_pool_mark from every iteration, and unswitching `kind == 0u` removes the per-read 4-way branch and keeps the
    cold fallback out of line. When many non-hoisted dm_pool_read_1d calls remain outside loops, marking dm_pool_read_1d
    noinline (except on mesh stages) prevents code bloat.
    """
    if 'dm_pool_read_1d(' not in src or ROW_POOL_READ not in src:
        return src
    code = _R1D_COMMENT.sub(lambda m: re.sub(r'[^\n]', ' ', m[0]), src)
    candidates = []
    hoisted_any = False
    for m in _R1D_DO.finditer(code):
        brace_open = m.end() - 1
        depth, i, n = 1, brace_open + 1, len(code)
        while i < n and depth:
            c = code[i]
            if c == '{': depth += 1
            elif c == '}': depth -= 1
            i += 1
        if depth: continue
        brace_close = i - 1
        wm = re.match(r'\s*while\s*\(', code[brace_close + 1:])
        if not wm: continue
        w_close, _ = _r1d_split_args(code, brace_close + 1 + wm.end() - 1)
        if w_close is None: continue
        sm = re.match(r'\s*;', code[w_close + 1:])
        if not sm: continue
        loop_start, loop_end = m.start(), w_close + 1 + sm.end()
        body_code = code[brace_open + 1:brace_close]
        body_src = src[brace_open + 1:brace_close]
        if _R1D_NESTED_LOOP.search(body_code):
            continue
        calls = []
        for cm in _R1D_CALL.finditer(body_code):
            c_close, args = _r1d_split_args(body_code, cm.end() - 1)
            if c_close is None or args is None or len(args) != 4: continue
            calls.append((cm.start(), c_close + 1, *(body_src[a:b].strip() for a, b in args)))
        if len(calls) < 2:
            continue
        # Count every variable write inside the loop body.
        write_counts = {}
        for wm2 in _R1D_WRITE.finditer(body_code):
            v = next(g for g in wm2.groups() if g)
            write_counts[v] = write_counts.get(v, 0) + 1
        written_vars = set(write_counts)
        # Walk top-level statements and brace depth inside body_code to find single-assignment local defs and first jump.
        local_defs = {}
        call_depths = {}
        call_idx = 0
        first_jump = len(body_code)
        jm = _R1D_JUMP.search(body_code)
        if jm: first_jump = jm.start()
        bdepth, st_start = 0, 0
        for pos, ch in enumerate(body_code):
            while call_idx < len(calls) and calls[call_idx][0] == pos:
                call_depths[call_idx] = bdepth
                call_idx += 1
            if ch == '{':
                bdepth += 1
            elif ch == '}':
                bdepth -= 1
                if bdepth == 0: st_start = pos + 1
            elif ch == ';' and bdepth == 0:
                stmt = body_code[st_start:pos + 1].strip()
                dm = _R1D_LOCAL_DECL.fullmatch(stmt)
                if dm and write_counts.get(dm[1], 0) == 1 and _r1d_pure_scalar(dm[2]):
                    local_defs[dm[1]] = (pos + 1, dm[2].strip())
                st_start = pos + 1
        slots, slot_map, call_slots = [], {}, []
        for idx, (cs, ce, pool_arg, idx_arg, xy_arg, lod_arg) in enumerate(calls):
            if _r1d_ids(pool_arg) & written_vars:
                call_slots.append(None)
                continue
            canon = _r1d_expand_idx(idx_arg, cs, local_defs)
            if _r1d_ids(canon) & written_vars:
                call_slots.append(None)
                continue
            # Ensure canon contains no memory dereferences beyond `<pool>->n`.
            canon_check = canon.replace(f'{pool_arg}->n', '0u')
            if not _r1d_pure_scalar(canon_check):
                call_slots.append(None)
                continue
            key = (pool_arg, re.sub(r'\s+', ' ', canon))
            uncond = call_depths.get(idx, 1) == 0 and cs < first_jump
            if uncond and key not in slot_map:
                slot_map[key] = len(slots)
                slots.append(key)
            call_slots.append(key)
        matched = [(idx, slot_map[k]) for idx, k in enumerate(call_slots) if k in slot_map]
        if len(matched) < 2:
            continue
        hoisted_any = True
        candidates.append((loop_start, brace_open, brace_close, loop_end, body_src, calls, slots, matched))
    # Duplicating the loop body into fast+cold paths wins on shaders with 1-3 hoisted loops (e.g. a single hot
    # ray-triangle loop), but shaders with 4+ unrolled loops inside a large outer loop pay heavy code-size and
    # noinline-call bloat; keep dm_r1d_slot hoisting there while emitting a single compact dm_r1d_read loop.
    allow_unswitch = len(candidates) <= 3
    edits = []
    for loop_start, brace_open, brace_close, loop_end, body_src, calls, slots, matched in candidates:
        im_indent = re.match(r'[ \t]*', src[src.rfind('\n', 0, loop_start) + 1:loop_start])
        indent = im_indent.group(0) if im_indent else ''
        prelude = ''.join(
            f'{indent}    dm_r1d_slot _dm_r1d_{sk} = dm_r1d_resolve({p_arg}, {c_idx});\n'
            for sk, (p_arg, c_idx) in enumerate(slots)
        )
        if allow_unswitch and len(slots) <= 4 and len(matched) >= 4:
            cond = ' && '.join(f'_dm_r1d_{sk}.kind == 0u' for sk in range(len(slots)))
            fast = _r1d_rewrite_loop(src, loop_start, brace_open, brace_close, loop_end, body_src, calls, matched, 'dm_r1d_read_buf', drop_lod=True)
            cold = _r1d_rewrite_loop(src, loop_start, brace_open, brace_close, loop_end, body_src, calls, matched, 'dm_r1d_read_cold', drop_lod=False)
            rep = (
                f'{{\n{prelude}'
                f'{indent}    if ({cond})\n{indent}    {{\n{indent}        {fast}\n{indent}    }}\n'
                f'{indent}    else\n{indent}    {{\n{indent}        {cold}\n{indent}    }}\n'
                f'{indent}}}'
            )
        else:
            single = _r1d_rewrite_loop(src, loop_start, brace_open, brace_close, loop_end, body_src, calls, matched, 'dm_r1d_read', drop_lod=False)
            rep = f'{{\n{prelude}{indent}    {single}\n{indent}}}'
        edits.append((loop_start, loop_end, rep))
    if edits:
        pieces, pos = [], 0
        for a, b, rep in edits:
            pieces.append(src[pos:a])
            pieces.append(rep)
            pos = b
        pieces.append(src[pos:])
        src = ''.join(pieces)
    if hoisted_any:
        hoist_defs = ROW_POOL_READ_HOIST_INLINE if stage == 'ms' else ROW_POOL_READ_HOIST
        src = src.replace(ROW_POOL_READ, ROW_POOL_READ + hoist_defs, 1)
    # Count remaining non-hoisted dm_pool_read_1d calls (excluding the definition itself).
    remaining = src.count('dm_pool_read_1d(') - 1
    if remaining >= _R1D_NOINLINE_THRESHOLD and stage != 'ms':
        src = src.replace(ROW_POOL_READ, ROW_POOL_READ_NOINLINE, 1)
    return src

_DISCARD = re.compile(r'\bdiscard_fragment\b')
_POOL_WRITES = re.compile(r'\[\[\s*depth\(|\[\[\s*sample_mask\s*\]\]|\[\[\s*stencil\s*\]\]|'
                          r'\.write\(|\bdm_buffer_write\b|\batomic_\w+_explicit\b|\.atomic_\w+\(|^\s*device\s', re.M)
_ARRAY_DEVICE_ACCESSOR = re.compile(
    r'^ +device T& operator \[\] \(size_t pos\) device\n *\{\n *return elements\[pos\];\n *\}', re.M)


def fragment_stores(src):
    """True when a fragment shader writes memory of its own (an image, a buffer, an atomic) or exports depth, coverage or stencil: what must not happen for a fragment the depth
    test hides, so such a shader is tested before it runs whenever the game asks for that (dmsh_build.py early_killer). The host's texture read tracking is not counted"""
    own = _r1d_strip_helpers(src)
    own = _ARRAY_DEVICE_ACCESSOR.sub('', own)
    return bool(_POOL_WRITES.search(own) or re.search(r'\bdevice\b', re.sub(r'\bconst\s+device\b', '', own)))


def pool_early_variant(src):
    """Return the eligible draw state for a fragment with host texture read tracking."""
    if POOL_MARK not in src or '[[early_fragment_tests]]' in src:
        return None
    own = _r1d_strip_helpers(src)
    # The template defines this accessor even when no writable device array is instantiated.
    # Leave the remaining device declarations and stores in the proof.
    own, removed = _ARRAY_DEVICE_ACCESSOR.subn('', own)
    if _POOL_WRITES.search(own) or re.search(r'\bdevice\b', re.sub(r'\bconst\s+device\b', '', own)):
        return None
    if _DISCARD.search(own):
        return 'read_only'
    return 'standard' if removed else None


def pool_arrays(src):
    """Ryujinx's arrays for a texture handle it cannot trace to one slot (<stage>_<t|s>_cb0_40000000, indexed by the handle's texture / sampler ID), sized to the whole ID ranges
    (Program.cs QueryTextureArrayLengthFromPool, 2^20 and 2^12) → a pointer to a pool the replay keeps per element type (nvn_mtl.m pool_gpu): struct spvPool_<name> { uint n; ulong seen;
    array<element, 1> e; }, read as (&e[0])[min(index, n)], n being the highest ID the host filled. A read of a texture pool also sets the ID's bit in the bitmap at seen (dm_pool_mark), as which IDs a
    shader reads is known only here: the host makes those textures instead of all of them. The word is read first, with a plain load: a bit is set once, so nearly every read costs a load, not an atomic. The struct declares one element: Metal's argument encoder walks every element
    of a declared array (AGX IndirectArgumentLayoutGen2::parseArray), and for 2^20 textures that took 57 ms and 66 MB per encoder (9.7 GB in Mario Party Superstars' prewarm);
    the elements are 8-byte resource IDs, so the pointer reaches the rest (checked on the GPU). Mario Party Superstars' characters read their light textures' handles from a
    storage buffer (6,370 pixel shaders). The argument IDs are then renumbered in member order, a pointer taking one and any other array its length, as the host lays the buffer out.
    Buffer textures and images keep their 32-entry slot arrays (tex_dyn_slots). ValueError on a use of a pool array the rewrite does not cover.
    An array of the handles in one of the game's uniform buffers (Ryujinx's texture array from a buffer, as long as a 64 KB buffer's handles, Program.cs QueryTextureArrayLengthFromBuffer) takes
    the same form: the host keeps a table of that buffer's handles, as long as its last handle (nvn_mtl.m htab_gpu), so the element index is unchanged and only the textures the table names are made.
    A table's reads are not marked: its index is an element of the table, not a texture ID, and the host has made every texture the table names already (it leaves seen 0). Marked through that
    null address, Fire Emblem Fortune's Weave's lighting pass took 197 ms a frame on an M1 Pro (PR #1738)"""
    body = re.search(r'struct spvDescriptorSetBuffer0\s*\{(.*?)\};', src, re.S)
    if not body: return src
    pools = {}
    def to_pointer(m):
        if int(m.group(3)) < POOL_MIN or not (pool_fallback(m.group(4)) or decode_ubo_tex(m.group(4).removesuffix('Smplr'))): return m.group(0)
        if pool_image(m.group(4)) and not pool_fallback(m.group(4)): raise ValueError(f'{m.group(4)}: a table of images from a uniform buffer')
        # element, length, marked (texture pools and writable non-buffer image pools: image pool marks track GPU writes to compressed-alias textures without copying every unrelated dispatch)
        name = m.group(4)
        el_ty = m.group(2)
        is_rw_img = pool_image(name) and ('access::write' in el_ty or 'access::read_write' in el_ty) and 'texture_buffer<' not in el_ty
        pools[name] = (el_ty, int(m.group(3)), ((el_ty != 'sampler' and not pool_image(name)) or is_rw_img) and pool_fallback(name) and not pool_row_fetch(name))
        return f'{m.group(1)}constant spvPool_{m.group(4)}* {m.group(4)} [[id('
    members = re.sub(r'^(\s*)array<(.+), (\d+)> (\w+) \[\[id\(', to_pointer, body.group(1), flags=re.M)
    if not pools: return src
    callable_pools = any(re.search(r'array<[^;\n]+>\s*&\s*' + re.escape(name) + r'\b', src) for name in pools)
    if callable_pools:
        src = _callable_pool_arrays(src, pools)
        body = re.search(r'struct spvDescriptorSetBuffer0\s*\{(.*?)\};', src, re.S)
        if body is None: raise ValueError('pool callable: descriptor definition was lost')
        members = re.sub(r'^(\s*)array<(.+), (\d+)> (\w+) \[\[id\(', to_pointer, body.group(1), flags=re.M)
    aid = 0
    def renumber(m):
        nonlocal aid
        a = re.fullmatch(r'array<.+, (\d+)>', m.group(2).strip())
        out = f'{m.group(1)}{m.group(2)} {m.group(3)} [[id({aid}){m.group(5)}]];'
        aid += int(a.group(1)) if a else 1
        return out
    members = re.sub(r'^(\s*)(.+?)\s+(\w+)\s*\[\[id\((\d+)\)((?:\s*,\s*\w+\(\d+\))*)\]\];', renumber, members, flags=re.M)
    structs = ''
    for nm, (el, _, _) in pools.items():
        if pool_row_fetch(nm):
            element = re.fullmatch(r'texture2d<([a-z]+)>', el)
            if not element:
                raise ValueError(f'{nm}: unexpected wrapped 1D texture type {el}')
            structs += f'struct spvPoolRows_{nm}\n{{\n    uint n;\n    ulong seen;\n    array<{el}, 1> e;\n}};\n\n'
            structs += f'struct spvPoolBuffers_{nm}\n{{\n    uint n;\n    uint bias;\n    ulong seen;\n    array<texture_buffer<float>, 1> e;\n}};\n\n'
            structs += f'struct spvPoolUBuffers_{nm}\n{{\n    uint n;\n    uint bias;\n    ulong seen;\n    array<texture_buffer<uint>, 1> e;\n}};\n\n'
            structs += f'struct spvPoolSBuffers_{nm}\n{{\n    uint n;\n    uint bias;\n    ulong seen;\n    array<texture_buffer<int>, 1> e;\n}};\n\n'
            structs += f'struct spvPool_{nm}\n{{\n    uint n;\n    constant spvPoolRows_{nm}* rows;\n    constant spvPoolBuffers_{nm}* buffers;\n    constant spvPoolUBuffers_{nm}* ubuffers;\n    constant spvPoolSBuffers_{nm}* sbuffers;\n}};\n\n'
        else:
            bias = '    uint bias;\n' if 'texture_buffer<' in el else ''
            structs += f'struct spvPool_{nm}\n{{\n    uint n;\n{bias}    ulong seen;\n    array<{el}, 1> e;\n}};\n\n'
    if any('texture_buffer<' in el for el, _, _ in pools.values()): structs = BUFFER_POOL_READ + structs
    row_fetches = any(pool_row_fetch(nm) for nm in pools)
    if row_fetches: structs = ROW_POOL_READ + structs
    marked = row_fetches or any(mk for _, _, mk in pools.values())
    if marked: structs = POOL_MARK + structs
    i = body.start()
    src = src[:i] + structs + src[i:body.start(1)] + members + src[body.end(1):]
    for nm in (() if callable_pools else pools):   # callable parameters and members were rewritten together above
        out, pos = [], 0
        for m in re.finditer(r'([\w.]+)\.%s\[' % re.escape(nm), src):
            if m.start() < pos: continue
            j = pool_index_end(src, m.end(), nm)
            base = f'{m.group(1)}.{nm}'
            index = f'min(uint({src[m.end():j - 1]}), {base}->n)'
            selected = f"dm_pool_mark({base}, {index})" if pools[nm][2] else index
            replacement = f'(&{base}->e[0])[{selected}]'
            out.append(src[pos:m.start()] + replacement); pos = j
        src = ''.join(out) + src[pos:]
        names = 3 if pools[nm][2] else 2   # each read names it twice, and once more in a mark; the member once (spvPool_<name> is one word)
        left = len(re.findall(r'\b%s\b' % re.escape(nm), src)) - names * len(re.findall(r'\.%s->e\[0\]\)\[' % re.escape(nm), src)) - 1
        if left: raise ValueError(f'{nm}: {left} uses of the pool array the rewrite does not cover')
    # Work from the last access backwards: a nested read's replacement is
    # already inside its caller's argument when the outer operation is wrapped.
    for access in reversed(list(re.finditer(r'\(&([\w.]+)->e\[0\]\)\[', src))):
        base = access[1]; name = base.rsplit('.', 1)[-1]
        if name not in pools or ('texture_buffer<' not in pools[name][0] and not pool_row_fetch(name)): continue
        first = access.end()
        end = pool_index_end(src, first, name)
        index = src[first:end - 1]
        if src.startswith(')', end) and src[:access.start()].endswith('spvImageFence('): continue   # a fence on the element (before a read of what this thread wrote): no coordinate to move
        end, replacement = _buffer_pool_operation(src, end, base, index, pool_row_fetch(name))
        src = src[:access.start()] + replacement + src[end:]
    # The mark stores to memory, so Metal would test this fragment shader against depth after running it: every covered pixel is shaded (no hidden surface removal) and the depth it tests differs by
    # an ulp from a prepass's, which fails an EQUAL pass along contours. The mark is the host's own, so it must not change when the test runs: early, unless the shader discards or writes depth, which
    # a test before it would get wrong (then it stays late, and only costs the shading)
    own = src.replace(POOL_MARK, '').replace(BUFFER_POOL_READ, '').replace(ROW_POOL_READ, '')
    if marked and not _DISCARD.search(own) and not _POOL_WRITES.search(own):
        src = re.sub(r'^(?<!\]\] )fragment\s', '[[early_fragment_tests]] fragment ', src, flags=re.M)
    return src

def reflect(key, stage, msl, res):
    """MSL argument buffer struct member → replay reflection: kind (same as nvn_refl.h) + NVN slot number + argument buffer member index"""
    body = re.search(r'struct spvDescriptorSetBuffer0\s*\{(.*?)\};', msl, re.S)
    binds = []
    # A member may carry attributes after its id: SPIRV-Cross marks the resources a fragment shader writes inside its interlock [[id(n), raster_order_group(0)]]
    # (Mario Party Superstars' light_primitive_point_cluster.bnsh, a storage buffer and two images); a member the pattern skipped left the host's argument buffer longer than the reflection
    members = list(re.finditer(r'^\s*(.+?)\s+(\w+)\s*\[\[id\((\d+)\)(?:\s*,\s*\w+\(\d+\))*\]\];', body.group(1) if body else '', re.M))
    if body and len(members) != body.group(1).count('[[id('): raise ValueError(f'{key}: an argument buffer member the reflection cannot read')
    for m in members:
        ty, nm, aid = m.group(1).strip(), m.group(2), int(m.group(3))
        e = {'msl_name': nm, 'msl_type': ty, 'arg_id': aid}
        prefix = 'spvPoolRows' if pool_row_fetch(nm) else 'spvPool'
        pool = re.search(r'struct %s_%s\s*\{\s*uint n;\s*(?:uint bias;\s*)?ulong seen;\s*array<(.+), \d+> e;' % (prefix, re.escape(nm)), msl) if ty == f'constant spvPool_{nm}*' else None
        if ty == 'sampler' and nm.endswith('Smplr' + abi.BORDER_TWIN):   # a sampler's twin (border_emu): the same sampler, its bit in the block in the order of the twins
            nm = nm[:-len(abi.BORDER_TWIN)]; e['border_bit'] = sum(1 for b in binds if 'border_bit' in b)
        if nm == abi.BORDER_MEMBER: e.update(kind=abi.KIND_BORDER)
        elif nm in dmsh_geometry.HELPERS: e.update(kind=abi.KIND_GEOMETRY, reg=dmsh_geometry.HELPERS[nm])
        elif pool and not pool_fallback(nm):   # a table of a uniform buffer's handles (pool_arrays): reg and off as an array of them, below
            ut, us = decode_ubo_tex(nm.removesuffix('Smplr'))   # pyright: ignore[reportGeneralTypeIssues]  (not None: pool_arrays made this pool only for a name it decodes)
            e.update(kind=abi.KIND_SAMP_HTAB if pool.group(1) == 'sampler' else abi.KIND_TEX_HTAB, elem=pool.group(1), reg=ut[0], off=ut[1], **({'soff': us[1], 'sreg': abi.SREG_C2} if us[0] == 'c2' else {}))
        elif pool:
            e.update(kind=abi.KIND_SAMP_POOL if pool.group(1) == 'sampler' else abi.KIND_IMG_POOL if pool_image(nm) else abi.KIND_TEX_POOL, elem=pool.group(1))
            if pool_row_fetch(nm): e['fetch1d'] = True
            if e['kind'] == abi.KIND_IMG_POOL and '.atomic_' in msl:
                # Each rewritten access is (&pool->e[0])[index]. Check this pool's call so a second, ordinary pool keeps its own usage.
                accesses = re.finditer(rf'\b{re.escape(nm)}->e\[0\]\)\[', msl)
                if any(msl.startswith('.atomic_', pool_index_end(msl, a.end(), nm)) for a in accesses):
                    e.update(atomic=True, rw=True)
        elif nm == abi.TEX_QUERY_MEMBER: e.update(kind=abi.KIND_TEX_QUERY)
        elif nm.startswith(abi.TEX_META_PREFIX) and nm[len(abi.TEX_META_PREFIX):].isdigit(): e.update(kind=abi.KIND_TEX_META, reg=int(nm[len(abi.TEX_META_PREFIX):]))
        elif nm == 'support_buffer': e.update(kind=abi.KIND_SUPPORT)
        elif c := re.fullmatch(r'[a-z]+_c(\d+)', nm):
            n = int(c.group(1))
            if 3 <= n <= 16:   # fixed: the slot's bytes the shader reads at fixed offsets, which the host makes readable (zeros past a shorter binding); the translator's own count (Program.cs)
                e.update(kind=abi.KIND_CBUF, reg=n - 3, fixed=next((b['fixed'] for b in res['cbufs'] if b['slot'] == n), 0))
            elif n == abi.CBSIZE_BANK: e.update(kind=abi.KIND_CBSIZE)   # the uniform slots' bound sizes, which the translator's reads at computed offsets compare with
            elif n == abi.TBIAS_BANK: e.update(kind=abi.KIND_TBIAS, n=buffer_bias_entries(res))   # the buffer textures' element offsets, which the translator adds to their coordinates (buffer_image_bias)
            elif n == abi.SBLEN_BANK: e.update(kind=abi.KIND_SBLEN)   # the bounded storage buffers' lengths, which their accesses compare with (Ryujinx TranslationFlags.MetalStorageBounds)
            else: e.update(kind=abi.KIND_C1 if n == 1 else abi.KIND_DRVCB, bank=n)
        elif sb := re.fullmatch(r'[a-z]+_s(\d+)', nm):
            e.update(kind=abi.KIND_SBUF, index=int(sb.group(1)))
        elif acc := re.fullmatch(r'[a-z]+_as_(\d+)', nm):
            e.update(kind=abi.KIND_AS, reg=int(acc.group(1)))
        elif not ty.startswith('array<') and (sep := decode_ubo_samp_id(nm.removesuffix('Smplr'))) and (ty == 'sampler' or sep[0] is not None):
            texture, sampler = sep
            if ty == 'sampler':
                e.update(kind=abi.KIND_SAMP_UBO, reg=sampler[0], off=sampler[1], raw_id=True)
                if texture is not None: e.update(sreg=texture[0], soff=texture[1])
            elif texture is not None:
                kind = abi.KIND_TBUF_UBO if 'texture_buffer' in ty else abi.KIND_TEX_UBO
                e.update(kind=kind, reg=texture[0], off=texture[1], sreg=sampler[0], soff=sampler[1], raw_id=True)
                if kind == abi.KIND_TBUF_UBO and (x := buffer_image_bias(nm, res)) is not None: e['tbx'] = x
        elif u := decode_ubo_tex(nm[:-5] if nm.endswith('Smplr') else nm):   # bindless: the handle is in a uniform buffer (reg = uniform slot, off = byte offset)
            ut, us = u
            other = () if us[0] in ('id', 'c2') or us == ut else (ut, us)   # handle type 1: the word of the other half, which the host ORs in (the compiler puts texture and sampler words in either order)
            if nm.endswith('Smplr') and us[0] == 'c2': e.update(kind=abi.KIND_SAMP_UBO, reg=ut[0], off=ut[1], soff=us[1], sreg=abi.SREG_C2)
            elif nm.endswith('Smplr'): e.update(kind=abi.KIND_SAMP_ID, reg=us[1]) if us[0] == 'id' else e.update(kind=abi.KIND_SAMP_UBO, reg=us[0], off=us[1], **({'soff': ut[1], 'sreg': ut[0]} if other else {}))
            elif 'texture_buffer' in ty:
                e.update(kind=abi.KIND_TBUF_UBO, reg=ut[0], off=ut[1], **({'soff': us[1], 'sreg': us[0]} if other else {}))
                if not ty.startswith('array<') and (x := buffer_image_bias(nm, res)) is not None: e['tbx'] = x   # a buffer texture: its index in the offset table (the host binds one texture here)
            else: e.update(kind=abi.KIND_TEX_UBO, reg=ut[0], off=ut[1], **({'soff': us[1], 'sreg': us[0]} if other else {}))
        elif decode_ubo_img(nm):
            e.update(kind=abi.KIND_IMG_UBO, reg=decode_ubo_img(nm)[0], off=decode_ubo_img(nm)[1])   # pyright: ignore[reportOptionalSubscript]  (not None: tested above)
            if (x := buffer_image_bias(nm, res)) is not None: e['tbx'] = x   # as KIND_IMG below
            if has_word(msl, nm + '.atomic_'): e['atomic'] = True   # as KIND_IMG below
        elif (po := decode_push_img(nm)) is not None:
            e.update(kind=abi.KIND_IMG_PUSH, off=po)
            if (x := buffer_image_bias(nm, res)) is not None: e['tbx'] = x   # as KIND_IMG below
            if has_word(msl, nm + '.atomic_'): e['atomic'] = True   # as KIND_IMG below
        elif c2d := c2_slot_array(nm, ty, res):   # proven c2-only dynamic slot array (BindlessElimination.IsC2SlotHandle)
            e.update(kind=c2d)
            if c2d == abi.KIND_TEX_C2D and 'texture_buffer' in ty and (x := buffer_image_bias(nm, res)) is not None: e['tbx'] = x
        elif c2_array(nm, ty) is not None:   # an array of the driver table's handles (c2_array): the replay fills element k from the slot whose c2 word is at off + 8k
            off, soff = c2_array(nm, ty)   # pyright: ignore[reportGeneralTypeIssues]  (not None: tested above)
            e.update(kind=abi.KIND_SAMP_C2A if nm.endswith('Smplr') else abi.KIND_TEX_C2A, off=off, **({'soff': soff} if soff is not None else {}))
            if not nm.endswith('Smplr') and 'texture_buffer' in ty and (x := buffer_image_bias(nm, res)) is not None: e['tbx'] = x   # an array of buffer textures: its first entry
        elif nm.endswith('Smplr'):   # handle type 0 = texture and sampler combined in one handle: the sampler index is taken from the high bits of that texture slot's handle
            t, s, handle_type = decode_tex(nm[:-5])  # pyright: ignore[reportGeneralTypeIssues]  (a sampler whose name does not decode stops the shader here)
            if handle_type == 3: e.update(kind=abi.KIND_SAMP_ID, reg=const_sampler(nm[:-5]))
            elif handle_type or (t is None and s is not None and s < abi.C2_SEP_SLOTS): e.update(kind=abi.KIND_SAMP, reg=s)
            else: e.update(kind=abi.KIND_SAMP_TEX, reg=t)
        else:
            d = decode_tex(nm)
            if not d: e.update(kind=abi.KIND_UNKNOWN)
            elif d[0] is None and d[1] is not None and d[1] < abi.C2_SEP_SLOTS and d[2] == 0 and ty.startswith(('texture', 'depth')):
                # Frostpunk's SMAA TEX/TEXS instructions read a whole handle from c2's sampler table.
                # Use that word's texture ID, including ID zero, through the driver-table binding path.
                e.update(kind=abi.KIND_TEX_C2A, off=SAMP_BASE + abi.C2_ROW * d[1])
            else: e.update(kind=abi.KIND_IMG if re.match(r'[a-z]+_i', nm) else (abi.KIND_TBUF if 'texture_buffer' in ty else abi.KIND_TEX), reg=d[0])
            # native texture atomics (dmsh_atomic.py): Metal allows them only on an R32Uint / R32Sint texture made with the shader-atomic usage, which the host checks for this slot
            if e.get('kind') == abi.KIND_IMG and has_word(msl, nm + '.atomic_'): e['atomic'] = True
            if e.get('kind') in (abi.KIND_IMG, abi.KIND_TBUF) and (x := buffer_image_bias(nm, res)) is not None: e['tbx'] = x   # a buffer image or texture: its index in the offset table
            # a 1D integer fetch the translator read as 2D rows of 16384 texels (Program.cs RecordTexelFetch1D): the host binds a texture buffer in this slot as such rows (nvn_mtl.m tbuf_as_2d)
            if e.get('kind') == abi.KIND_TEX and e.get('reg') in res.get('fetch1d', ()):
                e['fetch1d'] = True
                if has_word(msl, nm + '.get_width('): e['fetch1d_size'] = True   # also size-queried: a texture buffer of more than 16384 elements reports 16384 there
        if e.get('kind') in (abi.KIND_TEX, abi.KIND_TEX_UBO, abi.KIND_TEX_C2A, abi.KIND_TEX_C2D):
            if (x := buffer_image_bias(nm, res)) is not None and any(t.get('row_bias') and t.get('tbx') == x for t in res.get('textures', ())):
                e['tbx'] = x
                e['fetch1d'] = True
        binds.append(e)
    # Storage buffers: SPIR-V binding number → c0 offset → NVN storage buffer slot (c0 base SSBO[stage], C0_ROW bytes per slot)
    base = SSBO.get(stage)   # storage buffer base for the hull / domain stages has not been measured: a storage buffer there is reported with no slot
    sb_sorted = sorted(res['sbufs'], key=lambda b: b['binding'])
    for e in binds:
        if e['kind'] == abi.KIND_SBUF:
            b = sb_sorted[e['index']] if e['index'] < len(sb_sorted) else None
            off = b['cb_offset'] * 4 if b and b['cb_slot'] == 0 else None
            if b and b['cb_slot'] == abi.GMEM_MAP_CB_SLOT:   # not a game buffer: for addresses traced to no storage buffer, the host's pool table (offset 0) or the write log (DMSH_GMEM_LOG_CB_OFFSET)
                if b['cb_offset'] == abi.GMEM_LOG_CB_OFFSET: e.update(kind=abi.KIND_GMEM_LOG, rw=True); continue
                # rw: one of those accesses writes (the translator notes each one with its operation: Load, Store or an atomic)
                e.update(kind=abi.KIND_GMEM_MAP, rw=any(re.search(r'operation "(Store|Atomic\w*)" traced to no storage buffer', n) for n in res.get('notes', ())), pointers=gptr_sites(stage, res)); continue
            if stage == 'cs' and off is not None and abi.C0_CS_UBO <= off < abi.C0_CS_UBO + abi.C0_ROW * abi.C0_CS_UBO_SLOTS and (off - abi.C0_CS_UBO) % abi.C0_ROW == 0:
                e.update(kind=abi.KIND_UBO_PTR, reg=(off - abi.C0_CS_UBO) // abi.C0_ROW)   # compute-stage uniform slot r: address at c0[C0_CS_UBO + 0x10 r], read through global memory (checked against cs_lut_combine_c reading cb10[66])
            elif b and b['cb_slot'] == abi.PUSH_BANK:   # the address is one the game pushed (c[24]; PRAGMATA's compute buffer entries in push block 1): the host reads it from its push blocks
                e.update(kind=abi.KIND_SBUF_PUSH, off=b['cb_offset'] * 4)
            elif b and b['cb_slot'] >= 3:   # the address is in the game's own uniform buffer c[n] = uniform slot n - 3 (Monster Hunter Rise's compute shaders: c3 + 0x38); the replay reads it there
                e.update(kind=abi.KIND_SBUF_UBO, reg=b['cb_slot'] - 3, off=b['cb_offset'] * 4)
            else: e['reg'] = (off - base) // abi.C0_ROW if off is not None and base is not None and 0 <= off - base < abi.C0_ROW * abi.C0_SSBO_SLOTS and (off - base) % abi.C0_ROW == 0 else None
            e['rw'] = bool(b and b['flags'] & 1)   # BufferUsageFlags.Write; Program.cs serializes the translator enum unchanged (atomics count as writes too)
            if b and b['flags'] & 2:   # BufferUsageFlags.Bounded: its accesses compare with its entry in the length table (dmsh_abi.h DMSH_SBLEN_BANK), the translator's storage slot
                if e['kind'] not in (abi.KIND_SBUF, abi.KIND_UBO_PTR, abi.KIND_SBUF_UBO, abi.KIND_SBUF_PUSH) or not 0 <= b['slot'] < abi.SBLEN_SLOTS:
                    raise ValueError(f"{key}: storage buffer {e['msl_name']} is bounded but is a {e['kind']} binding, slot {b['slot']}")
                e['sbx'] = b['slot']
    if any('sbx' in e for e in binds) and not any(e['kind'] == abi.KIND_SBLEN for e in binds):
        raise ValueError(f'{key}: bounded storage buffers without their length table')
    return binds

_GPTR_SITE = re.compile(r'translator: gptr site (\d+): c(\d+)\[(\d+)\] \+(\d+)$')

def gptr_sites(stage, res):
    """Fixed pointer words in NVN storage slots, discovered by GlobalToStorage; metadata for the existing raw pool table, not GPU site entries."""
    sites = {}
    base = SSBO.get(stage)
    for note in res.get('notes', ()):
        m = _GPTR_SITE.match(note)
        if not m: continue
        k, cb_slot, cb_word, byte = map(int, m.groups())
        off = cb_word * 4
        reg = (off - base) // abi.C0_ROW if cb_slot == 0 and base is not None and 0 <= off - base < abi.C0_ROW * abi.C0_SSBO_SLOTS and (off - base) % abi.C0_ROW == 0 else -1
        sites[k] = [reg, byte]
    if sorted(sites) != list(range(len(sites))) or len(sites) > abi.GPTR_MAX: raise ValueError(f'gptr sites {sorted(sites)} are not 0..n-1 within {abi.GPTR_MAX}')
    return [sites[k] for k in range(len(sites)) if sites[k][0] >= 0]

DRV_FILL = {0: sorted({(b, b + abi.C0_ROW * abi.C0_SSBO_SLOTS) for k, b in SSBO.items() if k not in ('ts', 'ms')}),   # c0: storage buffer address tables (vertex / domain & compute / geometry / pixel; a task or mesh stage's: unfillable())
            2: [(TEX_BASE, SEPTEX_BASE), (IMG_BASE, IMG_BASE + abi.C2_ROW * IMG_SLOTS), (SEPTEX_BASE, SAMP_BASE), (SAMP_BASE, SAMP_BASE + abi.C2_ROW * abi.C2_SEP_SLOTS)]}   # c2: the handle tables above, all filled by the replay layer

INDEX_BUILTINS = {'gl_SampleID': (0, abi.C0_SAMPLE_BYTES - 1)}   # a computed index's inputs known to be bounded: the sample index, below the sample count (at most the table's bytes)
INDEX_DEF = re.compile(r'^\s*(?:int|uint)\s+(_\d+)\s*=\s*([^;\n]+);', re.M)
INDEX_SET = re.compile(r'^\s*(_\d+)\s*=', re.M)

def index_range(src, expr):
    """The range [lo, hi] of a computed vector index in the MSL, or None: an integer expression of literals and bounded builtins (INDEX_BUILTINS), through SPIRV-Cross's
    single-assignment int / uint temporaries and bit-casts, with + - * & | ^ << >> on non-negative values. Anything else (a float operation, a uniform read, a temporary
    assigned twice) gives None. PRAGMATA's 156 pixel shaders read the sample position table byte by byte at c0 0x620 + gl_SampleID (a689530d00090ebf: row 98)"""
    defs, sets = {}, set(INDEX_SET.findall(src))   # a temporary assigned again after its declaration (a loop's phi) has no single value
    for name, e in INDEX_DEF.findall(src): defs.setdefault(name, []).append(e)
    float_defs = dict(re.findall(r'^\s*float\s+(_\d+)\s*=\s*as_type<float>\(([\w.]+)\);', src, re.M))   # a bit-cast of a builtin into a float temporary keeps its bits
    import ast as _ast   # here, so the reflection tests can lift this function alone (test_dmsh_reflect.py builder_unfillable)
    def ev(n, depth):
        if depth > 64: return None
        if isinstance(n, _ast.Constant) and isinstance(n.value, int): return (n.value, n.value)
        if isinstance(n, _ast.Name):
            if n.id in INDEX_BUILTINS: return INDEX_BUILTINS[n.id]
            if n.id in float_defs and float_defs[n.id] in INDEX_BUILTINS and n.id not in sets: return INDEX_BUILTINS[float_defs[n.id]]
            if len(defs.get(n.id, ())) != 1 or n.id in sets: return None
            return parse(defs[n.id][0], depth + 1)
        if isinstance(n, _ast.Call) and isinstance(n.func, _ast.Name) and n.func.id == '_c' and len(n.args) == 1 and not n.keywords: return ev(n.args[0], depth + 1)
        if not isinstance(n, _ast.BinOp): return None
        a, b = ev(n.left, depth + 1), ev(n.right, depth + 1)
        if a is None or b is None: return None
        op = type(n.op)
        if op is _ast.Add: r = (a[0] + b[0], a[1] + b[1])
        elif op is _ast.Sub: r = (a[0] - b[1], a[1] - b[0])
        elif op is _ast.Mult: r = (a[0] * b[0], a[1] * b[1])
        elif op is _ast.RShift and b[0] == b[1] and b[0] < 32: r = (a[0] >> b[0], a[1] >> b[0])
        elif op is _ast.LShift and b[0] == b[1] and b[0] < 32: r = (a[0] << b[0], a[1] << b[0])
        elif op is _ast.BitAnd: r = (0, min(a[1], b[1]))
        elif op in (_ast.BitOr, _ast.BitXor): r = (0, (1 << max(a[1], b[1]).bit_length()) - 1)
        else: return None
        return r if 0 <= r[0] <= r[1] < 1 << 31 else None
    def parse(e, depth):
        e = re.sub(r'\b(?:as_type<\s*u?int\s*>|u?int)\s*\(', '_c(', e)   # integer casts and bit-casts keep a non-negative value's bits
        e = re.sub(r'\b(\d+)u\b', r'\1', e)
        try: tree = _ast.parse(e, mode='eval')
        except SyntaxError: return None
        return ev(tree.body, depth)
    return parse(expr, 0)

def drv_reads(src):
    """Reads of driver segments c0 / c2 in the MSL: constant index → byte range; a computed index whose range is known (index_range) → the rows it can read;
    any other non-constant index is recorded as dynamic"""
    out = {}
    for bank in (0, 2):
        offs, dyn = set(), False
        for m in re.finditer(r'fp_c%d\)\._m0\[([^\]]+)\]' % bank, src):
            idx = m.group(1).rstrip('u')
            if idx.isdigit(): offs.add(int(idx) * 16); continue
            r = index_range(src, m.group(1))
            if r and r[1] - r[0] < 16: offs.update(range(r[0] * 16, r[1] * 16 + 16, 16))
            else: dyn = True
        if offs or dyn: out[str(bank)] = {'vec4_offsets': sorted(offs), 'dynamic': dyn}
    return out

SAMPLE_ROWS = [(abi.C0_SAMPLE_TABLE, abi.C0_SAMPLE_TABLE + abi.C0_SAMPLE_BYTES), (abi.C0_SAMPLE_INFO, abi.C0_SAMPLE_INFO + abi.C0_ROW)]   # c0: the pixel stage's sample position rows

def unfillable(dr, stage):
    bad = []
    for bank, d in dr.items():
        fill = DRV_FILL[int(bank)] + (SAMPLE_ROWS if bank == '0' and stage == 'ps' else []) + ([(SSBO[stage], SSBO[stage] + abi.C0_ROW * abi.C0_SSBO_SLOTS)] if bank == '0' and stage in ('ts', 'ms') else [])
        if bank == '0' and stage == 'cs': fill = fill + [(abi.C0_CS_UBO, abi.C0_CS_UBO + abi.C0_ROW * abi.C0_CS_UBO_SLOTS)]   # compute's uniform address table, which the host fills
        # a computed index into c2 reads one of its handle tables, which the replay layer fills whole (nvn_mtl.m DRV2: EA SPORTS FC 27's lights read the separate texture words
        # at 0x168 + 8i to test each light's handle); c0 is filled only in its tables and words above, so a computed index there may read what the replay does not write.
        # The one computed c0 index known is GLSLC's sample position lookup in a pixel shader: a byte of the table at 0x620, at an index made of the sample index (PIXLD.MYINDEX)
        # and the pixel's place in the location grid masked by the words of the 0x630 row, at most 15 (Metroid Prime Remastered: 30 of its 438 shaders that read the sample index)
        if d['dynamic'] and bank == '0' and not (stage == 'ps' and abi.C0_SAMPLE_INFO in d['vec4_offsets']): bad.append(f'c{bank} dynamic index')
        for o in d['vec4_offsets']:
            # a read is a 16-byte row: overlapping any table is enough (Engage reads the c2+0x160 row for texture slot 0 at 0x168 in it)
            if not any(o < b and a < o + 16 for a, b in fill): bad.append(f'c{bank}+{o:#x}')
    return bad
