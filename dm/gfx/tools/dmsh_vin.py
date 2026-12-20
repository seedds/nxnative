# Shadow vertex inputs (<key>_bv): dmsh_build.py declares a vertex shader input an integer when its first translation only bit-casts it (int_inputs), and the game may still feed it
# a format of another class: a float-type format (half, unorm / snorm, 10:10:10:2, 11:11:10), whose converted float32 bits Maxwell's fetch puts in the register, or an 8 / 16-bit
# integer of the other signedness, which Maxwell widens by the format's own sign. Likewise, a float4 input that is bit-cast to int/uint (as_type<int|uint>) may be fed an 8 / 16-bit
# integer format (e.g. UE5 BLENDINDICES RGBA8UI or MHRise mixed float+int attributes). Metal's fetch reads a format only into an input of its own class, so the host converted or
# pulled those attributes (nvn_mtl.m vconv_bind / pull_conversion). This variant declares every integer input also as a float4 and as the integer of the other sign, and every
# as_type<int|uint>-referenced float4 input also as a uint4 and an int4, at unused Metal attribute indices in 0-30 (preferring 16-30 first, then unused 0-15), and ORs the bits into
# the input the body reads before it runs. The host sends each attribute to the index of its format's class and the zero buffer to the others (nvn_mtl.m vin_ct), so the shader sees
# Maxwell's register bits, whatever mix of formats a pipeline has.
# Built offline into a library of its own beside <key>_b, with the same argument buffer; entry points main0 / main0_z (the transform feedback entry is left out: those draws keep
# the CPU conversion). Usage: variant(msl) → (new MSL, [{'location', 'float' | 'sint' | 'uint'}]) or (None, reason)
import re

SLOT0, SLOT_END = 16, 31   # Metal vertex attribute indices 0..30 (prefer 16..30, then unused 0..15)

# Ryujinx's InstEmitAluHelper.FPMinMax emits bit-casts on pure float operands to order -0 below +0; strip those before scanning float4 inputs for integer bit-casts.
_FMNMX_RE = re.compile(
    r'^[ \t]+int (_\w+) = as_type<int>\([^\n]+\) << 1;\n'
    r'[ \t]+bool _\w+ = \1 == 0;\n'
    r'|^[ \t]+int (_\w+) = as_type<int>\([^\n]+\) \| as_type<int>\([^\n]+\);\n'
    r'[ \t]+int (_\w+) = \2 << 1;\n'
    r'[ \t]+bool (_\w+) = \3 == 0;\n'
    r'(?:[ \t]+float _\w+ = precise::(?:min|max)\([^\n]+\n)?'
    r'(?:[ \t]+int _\w+ = as_type<int>\([^\n]+\) & as_type<int>\([^\n]+\);\n)?'
    r'(?:[ \t]+(?:int|float) _\w+ = \4 \? [^\n]+\n)?',
    re.M,
)

def _float_int_uses(members, body):
    """float4 inputs referenced via as_type<int|uint> directly or through a local initialized from in.<name>."""
    scan = _FMNMX_RE.sub('', body)
    # Collect the casts once. A lookahead keeps a nested cast visible to the next match.
    casts = re.findall(r'\bas_type<u?int\d?>\(\s*(?=([A-Za-z_]\w*)(?:\.(\w+))?)', scan)
    if not casts: return []
    used = {field for var, field in casts if var == 'in'}
    names = {var for var, _ in casts}
    aliases = re.findall(r'\b(?:float|u?int)\d?\s+([A-Za-z_]\w*)\s*=\s*in\.(\w+)', scan)
    used.update(field for var, field in aliases if var in names)
    return [m for m in members if m[0] == 'float4' and m[1] in used]

def variant(msl):
    m = re.search(r'\nstruct main0_in\n\{\n(.*?)\n\};', msl, re.S)
    if not m: return None, ('no main0_in struct' if '[[stage_in]]' in msl else 'no integer input')   # no stage input: the shader reads no vertex attribute
    members = []
    for ln in m.group(1).split('\n'):
        mm = re.fullmatch(r'    (float4|uint4|int4) (m_\d+(?:_\d+)*) \[\[attribute\((\d+)\)\]\];', ln)   # m_28_0: an input array split per element
        if not mm: return None, 'an input declaration not understood: ' + ln.strip()[:60]
        members.append((mm.group(1), mm.group(2), int(mm.group(3))))
    body = msl[m.end():]
    cut = body.find('\nvertex void main0_tf(')
    if cut >= 0: body = body[:cut] + '\n'
    ints = [x for x in members if x[0] != 'float4']
    float_ints = _float_int_uses(members, body)
    if not ints and not float_ints: return None, 'no integer input'
    if any(l >= SLOT_END for _, _, l in members): return None, 'an input at attribute 31 or above'
    used = {l for _, _, l in members}
    free = iter([s for s in range(SLOT0, SLOT_END) if s not in used] + [s for s in range(SLOT0) if s not in used])
    shadows, extra = [], []
    int_sh = []
    for t, n, l in ints:   # a float4 shadow for every integer input first (half and normalized formats are the common case) ...
        slot = next(free, None)
        if slot is None: break
        extra.append(f'    float4 {n}_vf [[attribute({slot})]];'); e = {'location': l, 'float': slot}; shadows.append(e); int_sh.append(e)
    for e, (t, n, l) in zip(int_sh, ints):   # ... then the other signedness for integer inputs ...
        slot = next(free, None)
        if slot is None: break
        o = 'int4' if t == 'uint4' else 'uint4'
        extra.append(f'    {o} {n}_vo [[attribute({slot})]];'); e['sint' if o == 'int4' else 'uint'] = slot
    flt_sh = []
    for t, n, l in float_ints:   # ... then uint4 shadows for as_type<int|uint>-referenced float4 inputs (RGBA8UI / RGBA16UI) ...
        slot = next(free, None)
        if slot is None: break
        extra.append(f'    uint4 {n}_vu [[attribute({slot})]];'); e = {'location': l, 'uint': slot}; shadows.append(e); flt_sh.append(e)
    for e, (t, n, l) in zip(flt_sh, float_ints):   # ... then int4 shadows while indices last (RGBA8I / RGBA16I)
        slot = next(free, None)
        if slot is None: break
        extra.append(f'    int4 {n}_vs [[attribute({slot})]];'); e['sint'] = slot
    if not shadows: return None, 'no free attribute slots for shadow inputs'
    covered = {e['location']: e for e in shadows}
    head = msl[:m.end()] + '\n\nstruct main0_in_v\n{\n' + m.group(1) + '\n' + '\n'.join(extra) + '\n};'
    pro = '    main0_in in = {};\n'
    for t, n, l in members:
        e = covered.get(l)
        if not e:
            pro += f'    in.{n} = dm_in.{n};\n'
        elif t == 'float4':
            ors = (f' | dm_in.{n}_vu' if 'uint' in e else '') + (f' | as_type<uint4>(dm_in.{n}_vs)' if 'sint' in e else '')
            pro += f'    in.{n} = as_type<float4>(as_type<uint4>(dm_in.{n}){ors});\n'
        else:
            ors = f' | as_type<{t}>(dm_in.{n}_vf)' + (f' | as_type<{t}>(dm_in.{n}_vo)' if ('sint' in e or 'uint' in e) else '')
            pro += f'    in.{n} = dm_in.{n}{ors};\n'
    n_entry = 0
    for entry in ('main0', 'main0_z'):
        hdr = re.search(r'\nvertex main0_out %s\(main0_in in \[\[stage_in\]\]([^\n]*)\)\n\{\n' % entry, body)
        if not hdr:
            if entry == 'main0': return None, 'main0 signature not recognized'
            continue
        new = f'\nvertex main0_out {entry}(main0_in_v dm_in [[stage_in]]{hdr.group(1)})\n{{\n' + pro
        body = body[:hdr.start()] + new + body[hdr.end():]; n_entry += 1
    return head + body, shadows
