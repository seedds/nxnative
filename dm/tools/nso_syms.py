#!/usr/bin/env python3
"""Compare the SDK surface of two Switch games: dynamic symbols of NSO modules + this repo's HLE hook names.
Usage: nso_syms.py <repo dm/host dir> <gameA ExeFS | -> <gameB ExeFS>   (A = the game the host already supports, B = the new one; - = no reference game, compare with the host hooks only)
dm/games/profile_guess.py imports it (dynsyms, host_hooks) to guess a provisional profile."""
import collections, glob, os, re, struct, sys

def load(path):   # the module's image without bss (its dynamic tables lie in ro and data); nso.Error (a ValueError) on a damaged file
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import nso
    return bytes(nso.read(path).image)

def _read_symtab(img):   # (is_elf32, symtab, strtab, n) from MOD0's ELF64 or ELF32 dynamic table
    mod0 = struct.unpack_from('<I', img, 4)[0]
    assert img[mod0:mod0 + 4] == b'MOD0', 'no MOD0'
    dyn = mod0 + struct.unpack_from('<i', img, mod0 + 4)[0]
    tags = {}
    for i in range(4096):
        if dyn + i * 16 + 16 > len(img): break
        t, v = struct.unpack_from('<qQ', img, dyn + i * 16)
        if t == 0: break
        tags.setdefault(t, v)
    if 6 in tags and 5 in tags and tags.get(11, 24) == 24:
        symtab, strtab = tags[6], tags[5]
        n = struct.unpack_from('<I', img, tags[4] + 4)[0] if 4 in tags else (strtab - symtab) // 24
        return False, symtab, strtab, n
    tags32 = {}
    for i in range(4096):
        if dyn + i * 8 + 8 > len(img): break
        t, v = struct.unpack_from('<iI', img, dyn + i * 8)
        if t == 0: break
        tags32.setdefault(t, v)
    symtab, strtab = tags32[6], tags32[5]
    n = struct.unpack_from('<I', img, tags32[4] + 4)[0] if 4 in tags32 else (strtab - symtab) // 16
    return True, symtab, strtab, n


def dynsyms(img):
    is32, symtab, strtab, n = _read_symtab(img)
    out = []
    for i in range(1, n):
        if is32:
            name, value, size, info, other, shndx = struct.unpack_from('<IIIBBH', img, symtab + i * 16)
        else:
            name, info, other, shndx, value, size = struct.unpack_from('<IBBHQQ', img, symtab + i * 24)
        s = img[strtab + name:img.index(b'\0', strtab + name)].decode('latin1')
        if s: out.append((s, shndx != 0, info >> 4))
    return out

# Supported audio input opens: SDK 20+/21/22 InputStream (polling and event-based) and legacy AudioIn (all four overloads).
# ListAudioIns alone does not open capture.
_INPUT_STREAM_OPEN = '_ZN2nn5audio15OpenInputStreamEPNS0_15InputStreamTypeEPvmRKNS0_15AudioDeviceNameERKNS0_12StreamFormatEi'
_INPUT_STREAM_OPEN_EVENT = '_ZN2nn5audio15OpenInputStreamEPNS0_15InputStreamTypeEPNS_2os11SystemEventEPvmRKNS0_15AudioDeviceNameERKNS0_12StreamFormatEii'
_AUDIO_INPUT_OPENS = frozenset((
    _INPUT_STREAM_OPEN,
    _INPUT_STREAM_OPEN_EVENT,
    '_ZN2nn5audio11OpenAudioInEPNS0_7AudioInEPNS_2os11SystemEventEPKcRKNS0_16AudioInParameterE',
    '_ZN2nn5audio11OpenAudioInEPNS0_7AudioInEPKcRKNS0_16AudioInParameterE',
    '_ZN2nn5audio18OpenDefaultAudioInEPNS0_7AudioInEPNS_2os11SystemEventERKNS0_16AudioInParameterE',
    '_ZN2nn5audio18OpenDefaultAudioInEPNS0_7AudioInERKNS0_16AudioInParameterE',
))


def audio_input_capable(modules):
    for module in modules:
        if not module.name.endswith('.bin') or module.name.endswith('.tr.bin'): continue
        try: symbols = dynsyms(module.read_bytes())
        except (AssertionError, KeyError, IndexError, ValueError, struct.error): continue
        if any(name in _AUDIO_INPUT_OPENS and not defined for name, defined, _ in symbols): return True
    return False


def imports_prefix(modules, prefix):   # a module imports a symbol whose name starts with prefix, as loader.c dm_game_imports reads main and the NROs
    for module in modules:
        try: symbols = dynsyms(module.read_bytes())
        except (AssertionError, KeyError, IndexError, ValueError, struct.error): continue
        if any(not defined and name.startswith(prefix) for name, defined, _ in symbols): return True
    return False


def defined(img):   # {name: (offset, size)} of the module's defined dynamic symbols (ELF64 or ELF32); {} without a readable MOD0 symbol table
    try:
        is32, symtab, strtab, n = _read_symtab(img)
        out = {}
        for i in range(1, n):
            if is32:
                name, value, size, info, other, shndx = struct.unpack_from('<IIIBBH', img, symtab + i * 16)
            else:
                name, info, other, shndx, value, size = struct.unpack_from('<IBBHQQ', img, symtab + i * 24)
            if shndx: out[bytes(img[strtab + name:img.index(b'\0', strtab + name)]).decode('latin1')] = (value, size)
        return out
    except (AssertionError, KeyError, ValueError, IndexError, struct.error): return {}

def imports(exefs, mod='main'): return {s for s, defined, _ in dynsyms(load(os.path.join(exefs, mod))) if not defined}
def exports(exefs, mod='sdk'): return {s for s, defined, bind in dynsyms(load(os.path.join(exefs, mod))) if defined and bind in (1, 2)}
def sdk_exports(exefs):   # exports of sdk and every subsdk<N> module: some games (such as 30XX) ship Nintendo's SDK in subsdk0 with no sdk module
    mods = sorted((m for m in os.listdir(exefs) if m == 'sdk' or re.fullmatch(r'subsdk\d+', m)),
                  key=lambda m: (0 if m == 'sdk' else 1, 0 if m == 'sdk' else int(m[6:])))
    return set().union(*(exports(exefs, m) for m in mods))

def area(s):
    m = re.match(r'_ZN(?:K)?2nn(\d+)(\w+)', s)
    if m: n = int(m.group(1)); return 'nn::' + m.group(2)[:n]
    if s.startswith('nvn'): return 'nvn'
    if s.startswith('_Z'): return 'other C++'
    return 'C / libc'

def host_hooks(host, forced=True):
    """The names the host resolves imports to: HLE / HLE_FORCE hooks in dm/host/*.c and dm/gfx's (nn::vi, nv::, NVN), the libc passthrough table (hle_table.c L), the Vulkan layer (VK / VKB in dm/gfx/vk/*.m).
    forced=False leaves out the HLE_FORCE hooks: some wrap the module's own function (glslcCompile), so the module that defines it is still needed"""
    hooks, d = set(), glob.escape(host)   # escaped: brackets in a parent folder are a glob pattern
    for f in glob.glob(os.path.join(d, '*.c')) + glob.glob(os.path.join(d, '../gfx/*.c')) + glob.glob(os.path.join(d, '../gfx/nvn/*.c')):
        t = open(f, encoding='utf-8', errors='replace').read()
        hooks |= set(re.findall(r'\bHLE\(\s*"([^"]+)"', t))
        if forced: hooks |= set(re.findall(r'\bHLE_FORCE(?:_DIRECT|_ALIAS)?\(\s*"([^"]+)"', t))
        if os.path.basename(f) == 'hle_table.c': hooks |= set(re.findall(r'\bL\((\w+)\)', t))
    for f in glob.glob(os.path.join(d, '../gfx/vk/*.m')):
        hooks |= set(re.findall(r'^VKB?\((vk\w+),', open(f, encoding='utf-8', errors='replace').read(), re.M))
    return hooks

if __name__ == '__main__':
    host, A, B = sys.argv[1:4]
    hooks = host_hooks(host)
    import nso
    try: ia, ib, eb = (set() if A == '-' else imports(A)), imports(B), sdk_exports(B)   # A = -: no reference game, compare with the host hooks only
    except nso.Error as e: sys.exit(f'[RED] {e}')
    print('HLE hooks in host:', len(hooks), '| present in new game sdk exports:', len(hooks & eb))
    print('main imports: old game %d, new game %d, shared %d, new-only %d' % (len(ia), len(ib), len(ia & ib), len(ib - ia)))
    new = ib - ia
    by = collections.Counter(area(s) for s in new); allb = collections.Counter(area(s) for s in ib)
    print('\nnew game main imports by area (total / not imported by old game):')
    for k, v in allb.most_common(40): print('  %-22s %5d / %4d' % (k, v, by.get(k, 0)))
    print('\nexamples of new-only imports per area:')
    for k, _ in by.most_common(14):
        ex = sorted(s for s in new if area(s) == k)[:4]; print('  ' + k + ': ' + ', '.join(ex))
