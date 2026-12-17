#!/usr/bin/env python3
"""Generate dm/host/gen/arm32_bridges_gen.h from HLE_FORCE / HLE / swhle declarations.

Maps AArch64 host HLE and OpenGL/EGL symbols to their ARM32 (ILP32 / AAPCS-VFP) mangled names
and descriptor signatures ("ret:args") for hle_arm32.c's generic marshaller.
"""
import pathlib, re, sys

HANDLE_BY_VAL = (
    'FileHandle', 'DirectoryHandle', 'CacheStorageListHandle', 'AudioRendererHandle', 'AudioOutHandle', 'AudioInHandle',
)
HANDLE_OUT_PTR = (
    'FileHandle', 'DirectoryHandle', 'CacheStorageListHandle', 'AudioRendererHandle', 'AudioOutHandle', 'AudioInHandle',
)


def parse_params(raw):
    raw = raw.strip()
    if not raw or raw == 'void':
        return []
    parts, depth, cur = [], 0, []
    for ch in raw:
        if ch in '([':
            depth += 1
        elif ch in ')]':
            depth -= 1
        if ch == ',' and depth == 0:
            parts.append(''.join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append(''.join(cur).strip())
    return parts


# Separate handles wrap a uint64_t in a struct. AAPCS32 returns them through
# r0's hidden pointer, but passes them by value like the scalar combined handle.
NVN_HANDLE_STRUCTS = ('NVNseparateTextureHandle', 'NVNseparateSamplerHandle')
NVN_U64_TYPES = (
    'NVNtextureHandle', 'NVNimageHandle', 'NVNcommandHandle',
    'NVNbufferAddress', 'NVNtextureAddress',
    *NVN_HANDLE_STRUCTS,
)


# C++ HLE hooks whose AArch64 implementation returns an 8-byte aggregate struct in x0 (uint64_t/int64_t),
# which AAPCS32 returns in memory via a hidden sret pointer in r0 (LanguageCode, TimeSpan, PosixTime,
# CalendarTime, std::chrono::time_point). Verified against ARM32 nnSdk disassembly.
SRET_U64_FUNCS = frozenset((
    '_ZN2nn2oe18GetDesiredLanguageEv',
    '_ZN2nn8settings12LanguageCode4MakeENS0_8LanguageE',
    '_ZN2nn2oe25GetProgramTotalActiveTimeEv',
    '_ZN2nn5codec36GetHardwareOpusDecoderProcessingTimeEPKNS0_23HardwareOpusDecoderTypeE',
    '_ZN2nn5codec47GetHardwareOpusMultiStreamDecoderProcessingTimeEPKNS0_34HardwareOpusMultiStreamDecoderTypeE',
    '_ZN2nn4time19ToCalendarTimeInUtcERKNS0_9PosixTimeE',
    '_ZN2nn4time18ToPosixTimeFromUtcERKNS0_12CalendarTimeE',
    '_ZN2nn4time19StandardSteadyClock3nowEv',
    '_ZN2nn4time23StandardUserSystemClock3nowEv',
    '_ZN2nn4time26StandardNetworkSystemClock3nowEv',
    '_ZN2nn4time25AdjustableUserSystemClock3nowEv',
    '_ZN2nn4time28AdjustableNetworkSystemClock3nowEv',
    '_ZN2nn4time48CalculateStandardUserSystemClockDifferenceByUserERKNS0_13ClockSnapshotES3_',
))


def classify_ret(ret_c, mangled=''):
    if mangled in SRET_U64_FUNCS:
        return 'R'
    t = ' '.join(ret_c.replace('*', ' * ').split())
    if t == 'void':
        return 'v'
    if '*' in t:
        if 'char' in t:
            return 'S'
        return 'P'
    if t in NVN_HANDLE_STRUCTS:
        return 'R'
    if any(k in t for k in ('int64_t', 'uint64_t', 'long long', 'off_t', *NVN_U64_TYPES)):
        return 'l'
    if t == 'float':
        return 'f'
    if t == 'double':
        return 'd'
    return 'i'


def is_pointer_to_ptr_or_handle(param_c, mangled):
    t = ' '.join(param_c.replace('*', ' * ').split())
    if t.count('*') >= 2:
        return True
    # Out-parameter for opaque pointer-sized handle structs (FileHandle*, AudioRendererHandle*, Display**, Layer**)
    if '*' in t and 'const' not in t and any(h in mangled for h in HANDLE_OUT_PTR):
        if any(k in t for k in ('uint64_t *', 'void * *', 'handle', 'out')):
            # Only for the handle parameter, not an int64_t* file size in GetFileSize(int64_t *out, FileHandle h)
            if 'int64_t' not in t and 'size_t' not in t:
                return True
    return False


def classify_param(param_c, mangled, idx):
    t = ' '.join(param_c.replace('*', ' * ').split())
    if '...' in t:
        return None  # variadic: handle manually if needed
    # Function pointer parameter
    if '(*' in param_c:
        return 'i'
    # Check pointer-to-pointer (Display**, Layer**, void**, AudioRendererHandle*)
    if t.count('*') >= 2:
        return 'Q'
    if '*' in t:
        if 'size_t *' in t and 'const' not in t:
            return 'Z'
        # OpenFile(uint64_t *out, ...), OpenDirectory(uint64_t *out, ...), OpenAudioRenderer(void **h, ...)
        if idx == 0 and 'const' not in t and any(f'EPNS0_{len(h)}{h}E' in mangled or f'EPNS_{len(h)}{h}E' in mangled for h in HANDLE_OUT_PTR):
            return 'Q'
        return 'P'
    if t.startswith('float'):
        return 'f'
    if t.startswith('double'):
        return 'd'
    if any(k in t for k in ('size_t', 'uintptr_t', 'intptr_t', 'ssize_t', 'ptrdiff_t')):
        return 'i'
    if any(k in t for k in ('int64_t', 'uint64_t', 'long long', *NVN_U64_TYPES)):
        # Check if this uint64_t is actually a 4-byte ARM32 handle struct passed by value!
        if any(f'NS0_{len(h)}{h}E' in mangled or f'NS_{len(h)}{h}E' in mangled for h in HANDLE_BY_VAL):
            # In ReadFile/WriteFile/GetFileSize/SetFileSize, off is int64_t (l) while handle is uint64_t (H/X)!
            if 'uint64_t' in t:
                return 'X' if ('CloseFile' in mangled or 'CloseDirectory' in mangled or 'CloseCacheStorageList' in mangled) else 'H'
        return 'l'
    if any(k in t for k in ('int32_t', 'int ', 'short', 'signed')):
        if 'unsigned' not in t and 'uint' not in t:
            return 's'
    return 'i'


def split_mangled_head_tail(m):
    """Split _ZN...E<params> into (head including closing E of function name, params)."""
    if not m.startswith('_ZN'):
        return m, ''
    # Walk nested name components until depth returns to 0
    i, depth = 2, 0
    n = len(m)
    while i < n:
        c = m[i]
        if c == 'N' or c == 'I':
            depth += 1
            i += 1
        elif c == 'E':
            depth -= 1
            i += 1
            if depth == 0:
                return m[:i], m[i:]
        elif c == 'L':
            i += 1
            if i < n and m[i].isalpha():
                i += 1
            while i < n and (m[i].isdigit() or m[i] == 'n'):
                i += 1
        elif c.isdigit():
            j = i
            while j < n and m[j].isdigit():
                j += 1
            ln = int(m[i:j])
            i = j + ln
        elif c == 'S':
            i += 1
            while i < n and m[i] != '_':
                i += 1
            if i < n:
                i += 1
        else:
            i += 1
    return m, ''


def parse_mangled_params(tail):
    """Split an Itanium C++ mangled parameter list into individual parameter type strings."""
    out, i, n = [], 0, len(tail)

    def read_type():
        nonlocal i
        start = i
        while i < n and tail[i] in 'PRKVO':
            i += 1
        if i >= n:
            return tail[start:i]
        c = tail[i]
        if c == 'N':
            i += 1
            depth = 1
            while i < n and depth > 0:
                ch = tail[i]
                if ch in 'NI':
                    depth += 1
                    i += 1
                elif ch == 'E':
                    depth -= 1
                    i += 1
                elif ch.isdigit():
                    j = i
                    while j < n and tail[j].isdigit():
                        j += 1
                    i = j + int(tail[i:j])
                elif ch == 'S':
                    i += 1
                    while i < n and tail[i] != '_':
                        i += 1
                    if i < n:
                        i += 1
                else:
                    i += 1
        elif c == 'S':
            i += 1
            if i < n and tail[i] in 'tabdio':
                i += 1
            else:
                while i < n and tail[i] != '_':
                    i += 1
                if i < n:
                    i += 1
        elif c == 'D':
            i += 2
        elif c == 'F':
            i += 1
            while i < n and tail[i] != 'E':
                read_type()
            if i < n:
                i += 1
        elif c.isdigit():
            j = i
            while j < n and tail[j].isdigit():
                j += 1
            i = j + int(tail[i:j])
        else:
            i += 1
        return tail[start:i]

    while i < n:
        out.append(read_type())
    return out


def arm32_mangled_variants(m, params, arg_chs):
    """Return list of (arm32_mangled, arm32_arg_chs) corresponding to AArch64 mangled name m."""
    head, tail = split_mangled_head_tail(m)
    head32 = re.sub(r'ILm(\d+)E', r'ILj\1E', head)
    if not tail:
        return [(head32, arg_chs)] if head32 != m else []

    def map_tail(t, m_char):
        out = []
        i, n = 0, len(t)
        while i < n:
            c = t[i]
            if c.isdigit():
                j = i
                while j < n and t[j].isdigit():
                    j += 1
                ln = int(t[i:j])
                out.append(t[i:j + ln])
                i = j + ln
            elif c == 'S':
                j = i + 1
                while j < n and t[j] != '_':
                    j += 1
                out.append(t[i:j + 1])
                i = j + 1
            elif c == 'I' and i + 2 < n and t[i:i + 3] == 'ILm':
                j = i + 3
                while j < n and t[j].isdigit():
                    j += 1
                out.append('ILj' + t[i + 3:j])
                i = j
            elif c == 'm':
                out.append(m_char)
                i += 1
            elif c == 'l':
                out.append('x')
                i += 1
            else:
                out.append(c)
                i += 1
        return ''.join(out)

    # For 'j' variant (size_t on ARM32): only uint64_t C params whose mangled type is actually 'm' / 'Pm'
    # shrink to 32-bit 'i' / 'Z' on ARM32; true 64-bit types (e.g. nn::ncm::SystemDataId) stay 'l'.
    mparams = parse_mangled_params(tail)
    this_off = 1 if len(params) == len(mparams) + 1 else 0
    has_pm = 'Pm' in mparams
    chs_j = list(arg_chs)
    for idx, p in enumerate(params):
        mi = idx - this_off
        mp = mparams[mi] if 0 <= mi < len(mparams) else ''
        if mp == 'm' and 'uint64_t' in p and '*' not in p and chs_j[idx] == 'l':
            chs_j[idx] = 'i'
        elif (mp == 'Pm' or (mp.startswith('S') and has_pm)) and 'uint64_t' in p and '*' in p and 'const' not in p and chs_j[idx] == 'P':
            chs_j[idx] = 'Z'

    res = []
    seen = {m}
    cand_j = head32 + map_tail(tail, 'j')
    if cand_j not in seen:
        seen.add(cand_j)
        res.append((cand_j, chs_j))
    cand_y = head32 + map_tail(tail, 'y')
    if cand_y not in seen:
        seen.add(cand_y)
        res.append((cand_y, list(arg_chs)))
    return res


def main():
    if len(sys.argv) != 2:
        sys.exit('usage: gen_arm32_bridges.py <out.h>')
    out_path = pathlib.Path(sys.argv[1])
    repo = pathlib.Path(__file__).resolve().parents[2]

    entries = {}  # arm32_name -> (host_name, sig, is_force)

    def add_entry(name, host_name, sig, is_force):
        if name not in entries:
            entries[name] = (host_name, sig, is_force)

    # 1. Scan all HLE_FORCE / HLE_FORCE_DIRECT / HLE macros across dm/host and dm/gfx
    # Skip HLE_FORCE hooks that call back into 64-bit guest code via guest_sym()
    SKIP_FORCE = {
        '_ZN2nn3mem17StandardAllocator8AllocateEm',
        '_ZN2nn3mem17StandardAllocator8AllocateEmm',
        '_ZN2nn6fontll18ScalableFontEngine8LoadFontEPcPKvjj',
        # In-process CPU audio renderer hooks call back into 64-bit guest_sym;
        # 32-bit games use the host audren:u HIPC service (hle_audren_sv.c).
        '_ZN2nn5audio30GetAudioRendererWorkBufferSizeERKNS0_22AudioRendererParameterE',
        '_ZN2nn5audio17OpenAudioRendererEPNS0_19AudioRendererHandleEPNS_2os11SystemEventERKNS0_22AudioRendererParameterEPvm',
        '_ZN2nn5audio17OpenAudioRendererEPNS0_19AudioRendererHandleERKNS0_22AudioRendererParameterEPvm',
        '_ZN2nn5audio18CloseAudioRendererENS0_19AudioRendererHandleE',
        '_ZN2nn5audio6server16UpsamplerManager8AllocateEv',
        '_ZN2nn5audio6server24AudioRendererManagerImpl17AudioRendererImpl29ExecuteAudioRendererRenderingEv',
        '_ZN2nn5audio6server17AudioRenderSystem29ExecuteAudioRendererRenderingEv',
        '_ZN2nn5audio6server17AudioRenderSystem6UpdateEPvmS3_mPKvm',
        # glslcCompile calls guest_sym("glslcCompile")
        'glslcCompile',
        # AddressSpaceAllocator hooks call back into 64-bit sdk_sym()
        '_ZN2nn2os6detail21AddressSpaceAllocatorC1Emmm',
        '_ZN2nn2os6detail21AddressSpaceAllocatorC2Emmm',
        '_ZN2nn2os6detail25AddressSpaceAllocatorBaseImmEC2EmmmPKNS1_36AddressSpaceAllocatorForbiddenRegionEm',
        '_ZN2nn2os6detail21AddressSpaceAllocator13AllocateSpaceEmm',
        '_ZN2nn2os6detail25AddressSpaceAllocatorBaseImmE13AllocateSpaceEmmm',
        '_ZN2nn2os6detail25AddressSpaceAllocatorBaseImmE13AllocateSpaceEmmmPFmmE',
    }
    pat_force = re.compile(
        r'(?<![A-Z_])HLE_FORCE\s*\(\s*"([^"]+)"\s*,\s*"(?:[^"\\]|\\.)*"\s*,\s*([^,]+?)\s*,\s*\w+\s*,\s*([^)]*)\)',
        re.S,
    )
    pat_hle = re.compile(
        r'(?<![A-Z_])HLE\s*\(\s*"([^"]+)"\s*,\s*([^,]+?)\s*,\s*\w+\s*,\s*([^)]*)\)',
        re.S,
    )
    pat_nvn = re.compile(
        r'(?<![A-Z_])NVN(?:_NOPROTO)?\s*\(\s*(\w+)\s*,\s*([^,]+?)\s*,\s*([^)]*)\)',
        re.S,
    )
    for root in (repo / 'dm/host', repo / 'dm/gfx'):
        for f in sorted(root.rglob('*.[cm]')):
            if 'tests' in f.parts or f.name == 'hle_arm32.c':
                continue
            txt = f.read_text(errors='replace')
            for m in pat_force.finditer(txt):
                mangled, ret_c, params_c = m.group(1), m.group(2), m.group(3)
                if mangled in SKIP_FORCE:
                    continue
                params = parse_params(params_c)
                if len(params) > 12:
                    continue
                ret_ch = classify_ret(ret_c, mangled)
                arg_chs = [classify_param(p, mangled, i) for i, p in enumerate(params)]
                if any(a is None for a in arg_chs):
                    continue
                sig = f'{ret_ch}:{"".join(arg_chs)}'
                add_entry(mangled, mangled, sig, 1)
                for v, vchs in arm32_mangled_variants(mangled, params, arg_chs):
                    add_entry(v, mangled, f'{ret_ch}:{"".join(vchs)}', 1)
            for m in pat_hle.finditer(txt):
                mangled, ret_c, params_c = m.group(1), m.group(2), m.group(3)
                params = parse_params(params_c)
                if len(params) > 12:
                    continue
                ret_ch = classify_ret(ret_c, mangled)
                arg_chs = [classify_param(p, mangled, i) for i, p in enumerate(params)]
                if any(a is None for a in arg_chs):
                    continue
                sig = f'{ret_ch}:{"".join(arg_chs)}'
                add_entry(mangled, mangled, sig, 0)
                for v, vchs in arm32_mangled_variants(mangled, params, arg_chs):
                    add_entry(v, mangled, f'{ret_ch}:{"".join(vchs)}', 0)
            for m in pat_nvn.finditer(txt):
                nm, ret_c, params_c = m.group(1), m.group(2), m.group(3)
                params = parse_params(params_c)
                if len(params) > 12:
                    continue
                ret_ch = classify_ret(ret_c)
                arg_chs = [classify_param(p, nm, i) for i, p in enumerate(params)]
                if any(a is None for a in arg_chs):
                    continue
                add_entry(nm, nm, f'{ret_ch}:{"".join(arg_chs)}', 0)
            if f.name == 'hle_nvn.c':
                gn = re.search(r'static const char \*const g_nops\[\]\s*=\s*\{([^}]+)\}', txt, re.S)
                if gn:
                    for nm in re.findall(r'"(nvn\w+)"', gn.group(1)):
                        add_entry(nm, nm, 'v:', 0)

    lines = [
        '// Auto-generated by dm/tools/gen_arm32_bridges.py — do not edit by hand.',
        'static const arm32_bridge_ent g_gen_bridges[] = {',
    ]
    for nm in sorted(entries):
        hnm, sig, is_f = entries[nm]
        hfield = 'NULL' if hnm == nm else f'"{hnm}"'
        lines.append(f'    {{ "{nm}", {hfield}, "{sig}", NULL, {is_f} }},')
    lines.append('};')
    lines.append(f'static const size_t g_ngen_bridges = {len(entries)};')
    content = '\n'.join(lines) + '\n'
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not out_path.exists() or out_path.read_text() != content:
        out_path.write_text(content)
    print(f'gen_arm32_bridges: {len(entries)} entries -> {out_path}', file=sys.stderr)


if __name__ == '__main__':
    main()
