"""Shared synthetic ARM64 image builders and patch-registry fixtures for rewriter patch tests."""
import ast
import importlib.util
from pathlib import Path
import sys
from typing import Any

REPO = Path(__file__).resolve().parents[3]
_tools_dir = str(REPO / 'dm/tools')
_games_dir = str(REPO / 'dm/games')
if _tools_dir not in sys.path:
    sys.path.insert(0, _tools_dir)
if _games_dir not in sys.path:
    sys.path.insert(0, _games_dir)
import game   # noqa: E402

FILES = [REPO / 'dm/tools/sdk_patches.py'] + sorted((REPO / 'dm/games').glob('*/patches.py'))


def load(path, n):
    spec = importlib.util.spec_from_file_location(f'patches_{n}', path)
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


MODS = {p: load(p, n) for n, p in enumerate(FILES)}

# Execute the driver's actual file discovery and registry without loading a game image.
_source = REPO / 'dm/tools/patch_nso.py'
_tree = ast.parse(_source.read_text())
_start = next(i for i, n in enumerate(_tree.body) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == 'SHARED')
_end = next(i for i, n in enumerate(_tree.body[_start:], _start) if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) == 'BUILD_ID')
REGISTRY_CODE = compile(ast.Module(body=_tree.body[_start:_end], type_ignores=[]), str(_source), 'exec')
_STUB_ADDRESS_FN = next(n for n in _tree.body if isinstance(n, ast.FunctionDef) and n.name == 'stub_address')
STUB_ADDRESS_CODE = compile(ast.Module(body=[_STUB_ADDRESS_FN], type_ignores=[]), str(_source), 'exec')


def builds_of(g):   # {build ID: module name} of a profile's build rows (a profile or its title ID)
    return {bid: m for row in (game.load(g) if isinstance(g, str) else g).builds().values() for m, bid in row.items() if m != 'display'}


class PatchFixtureMixin:
    assertEqual: Any

    def _make_fde_image(self, fns):
        import struct
        out = bytearray(0x4000)
        struct.pack_into('<I', out, 4, 0x20)
        out[0x20:0x24] = b'MOD0'
        struct.pack_into('<ii', out, 0x30, 0x3000 - 0x20, 0x300c + len(fns) * 8 - 0x20)
        out[0x3000:0x3004] = bytes((1, 0x1b, 3, 0x3b))
        struct.pack_into('<iI', out, 0x3004, 0x3200 - 0x3004, len(fns))
        struct.pack_into('<II', out, 0x3200, 16, 0)
        out[0x3208:0x3211] = b'\x01zR\0\x04\x78\x1e\x01\x1b'
        for i, (s, ws) in enumerate(sorted(fns.items())):
            struct.pack_into('<' + 'I' * len(ws), out, s, *ws)
            fde = 0x3240 + i * 24
            struct.pack_into('<ii', out, 0x300c + i * 8, s - 0x3000, fde - 0x3000)
            struct.pack_into('<IIiI', out, fde, 16, fde + 4 - 0x3200, s - (fde + 8), len(ws) * 4)
        return out

    def _stub_address(self, img):
        import struct
        env = {'struct': struct, 'ORIG_TEXT': img}
        exec(STUB_ADDRESS_CODE, env)
        return lambda off, lo_off=None: env['stub_address'](off, 'stub', lo_off)

    def _run_stub_ctx(self, rule, base, others, found, img, *, patch_base=0x1800, slot=None, state=0x2800, unity_qs=None, unity_target=None):
        import types
        emitted, sites, puts = [], [], []
        addr_fn = (lambda off, lo_off=None: slot) if slot is not None else self._stub_address(img)
        ctx = types.SimpleNamespace(
            base=base, others=others, found=found, state=state if slot is None else slot,
            render_scale=0, step_max=0, capabilities=set(), unity_qs=unity_qs, unity_target=unity_target,
            here=lambda: patch_base + 4 * len(emitted),
            emit=lambda w: emitted.append(w & 0xffffffff),
            site=lambda off, orig: sites.append((off, orig)),
            put=lambda off, words, why: puts.append((off, list(words), why)),
            address=addr_fn,
        )
        rule['stub'](ctx)
        for off, orig in sites:
            want = bytes.fromhex(orig)
            self.assertEqual(bytes(img[off:off + len(want)]), want)
        return emitted, sites, puts

    def _adrp_add_insns(self, pc, target, reg):
        page_delta = ((target & ~0xfff) - (pc & ~0xfff)) >> 12
        w0 = 0x90000000 | ((page_delta & 3) << 29) | (((page_delta >> 2) & 0x7ffff) << 5) | reg
        w1 = 0x91000000 | ((target & 0xfff) << 10) | (reg << 5) | reg
        return w0, w1

    def _make_fde_import_image(self, fns, sym_plts):
        """Build a minimal 0x6000-byte MOD0+FDE image with PLT import stubs {sym: plt_off}."""
        import struct
        from nso_asm import ADRP
        out = self._make_fde_image(fns)
        out.extend(bytes(0x2000))  # extend to 0x6000 for dynamic/plt metadata cleanly below 0x4000..0x6000
        struct.pack_into('<i', out, 0x24, 0x4000 - 0x20)  # MOD0->DT_DYNAMIC at 0x4000
        strtab, symtab, jmprel, got = 0x4200, 0x4400, 0x4800, 0x5000
        str_pos = strtab + 1
        items = list(sym_plts.items())
        for idx, (sym, plt) in enumerate(items, 1):
            raw = sym.encode('ascii') + b'\0'
            out[str_pos:str_pos + len(raw)] = raw
            struct.pack_into('<I', out, symtab + idx * 24, str_pos - strtab)
            str_pos += len(raw)
            slot = got + idx * 8
            struct.pack_into('<QQq', out, jmprel + (idx - 1) * 24, slot, (idx << 32) | 1026, 0)
            lo = slot & 0xfff
            struct.pack_into(
                '<4I', out, plt,
                ADRP(16, plt, slot),
                0xf9400211 | ((lo // 8) << 10),
                0x91000210 | (lo << 10),
                0xd61f0220,
            )
        dyn = [(5, strtab), (6, symtab), (20, 7), (23, jmprel), (2, len(items) * 24), (0, 0)]
        for i, (t, v) in enumerate(dyn):
            struct.pack_into('<qQ', out, 0x4000 + i * 16, t, v)
        return out


def _synth_module(*, funcs, code_writes=(), ro_writes=(), imports=(), relas=(), text_end=0x2000, img_size=0x6000):
    """Build a minimal synthetic Module with MOD0, DT_JMPREL PLT imports, DT_RELA, code, and rodata."""
    import struct
    img = bytearray(img_size)
    # MOD0 at 0x10 pointing to DT_DYNAMIC at text_end + 0x100
    dyn = text_end + 0x100
    struct.pack_into('<I', img, 4, 0x10)
    img[0x10:0x14] = b'MOD0'
    struct.pack_into('<i', img, 0x14, dyn - 0x10)
    strtab, symtab, jmprel, rela_base, got_base = (
        text_end + 0x200, text_end + 0x600, text_end + 0xa00, text_end + 0xd00, text_end + 0x1000
    )
    for off, words in code_writes:
        struct.pack_into(f'<{len(words)}I', img, off, *words)
    for off, data in ro_writes:
        img[off:off + len(data)] = data
    dyn_entries = []
    if imports:
        dyn_entries.extend([(5, strtab), (6, symtab), (23, jmprel), (2, 24 * len(imports)), (20, 7)])
        s_pos = strtab + 1
        for idx, (plt_pc, sym_name) in enumerate(imports, 1):
            raw = sym_name.encode('ascii') + b'\0'
            img[s_pos:s_pos + len(raw)] = raw
            struct.pack_into('<I', img, symtab + idx * 24, s_pos - strtab)
            s_pos += len(raw)
            got = got_base + idx * 8
            struct.pack_into('<QQq', img, jmprel + (idx - 1) * 24, got, (idx << 32) | 1026, 0)
            imm = ((got & ~0xfff) - (plt_pc & ~0xfff)) >> 12
            lo = (got & 0xfff) // 8
            struct.pack_into('<4I', img, plt_pc,
                             0x90000010 | ((imm & 3) << 29) | (((imm >> 2) & 0x7ffff) << 5),
                             0xf9400211 | (lo << 10),
                             0x91000210 | ((lo * 8) << 10),
                             0xd61f0220)
    if relas:
        dyn_entries.extend([(7, rela_base), (8, 24 * len(relas))])
        for idx, (slot, target) in enumerate(relas):
            struct.pack_into('<QQq', img, rela_base + idx * 24, slot, 1027, target)
    if dyn_entries:
        dyn_entries.append((0, 0))
        for i, (t, v) in enumerate(dyn_entries):
            struct.pack_into('<qQ', img, dyn + i * 16, t, v)
    from nso_match import Image
    mod = Image.__new__(Image)
    mod.image, mod.text_end, mod.functions = bytes(img), text_end, dict(funcs)
    mod.imports, mod.bodies, mod.fingerprints = None, {}, {}
    return mod


def _adrp_enc(reg, pc, tgt):
    imm = ((tgt & ~0xfff) - (pc & ~0xfff)) >> 12
    return 0x90000000 | ((imm & 3) << 29) | (((imm >> 2) & 0x7ffff) << 5) | reg


def _add_imm_enc(rd, rn, imm):
    return 0x91000000 | ((imm & 0xfff) << 10) | (rn << 5) | rd


def _branch_enc(op, pc, tgt):
    return op | (((tgt - pc) // 4) & 0x3ffffff)
