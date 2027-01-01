#!/usr/bin/env python3
"""ExeFS code patches of mods (IPS, IPS32, IPSwitch .pchtxt), applied to a module before relayout and rewriting
(patch_nso.py, docs/reference/rewriter.md "Code patches of mods rewritten with the module").

  DM_EXEFS_PATCHES=<dir>[:<dir>...]   folders of patch files, in priority order (first wins)
  - IPS ("PATCH" ... "EOF") and IPS32 ("IPS32" ... "EEOF"): offsets count from the NSO header (image offset = offset - 0x100);
    the file is named after the module's build ID in hex (at least 16 hex digits)
  - pchtxt: "@nsobid-<build ID>" names the module, "@flag offset_shift <n>" shifts every offset, "@little-endian" /
    "@big-endian", "@enabled" / "@disabled" groups, "@stop"; "<hex offset> <hex bytes>" or "<hex offset> \"<string>\"",
    "//" or "#" comments
  - fails closed on missing folders, folders holding module binaries (main, main.npdm, sdk, rtld, subsdk<N>),
    malformed files for this module, out-of-image records, or conflicting writes between patches

Why before relayout and rewriting: applying patches to the raw NSO image lets mod_layout.py shift .data writes and
mod PC-relative references into .data, and lets patch_nso.py rewrite x18, system calls, timers, stack alignment, and
exclusive accesses in mod code so the result runs safely on both Mac and iOS. Words the patch wrote in .text that its
code does not reach (code_words) are treated as inline data blocks and left intact."""
from __future__ import annotations

import os
from pathlib import Path
import re
import struct

HEADER = 0x100   # NSO header size: IPS/pchtxt offsets count from it
MODULE_FIXED = {'main', 'main.npdm', 'sdk', 'rtld'}
SUBSDK_RE = re.compile(r'^subsdk[0-9]+$')
HEX_BID_RE = re.compile(r'^[0-9A-Fa-f]{16,}$')
TERMINAL = {'b', 'br', 'braa', 'brab', 'braaz', 'brabz', 'ret', 'retaa', 'retab', 'brk', 'udf', 'eret', 'hlt'}


class Error(ValueError):
    pass


def is_module_file(name: str) -> bool:
    low = name.lower()
    return low in MODULE_FIXED or bool(SUBSDK_RE.match(low))


def parse_ips(d: bytes) -> list[tuple[int, bytes]] | None:
    """Return [(image_offset, bytes)] for an IPS or IPS32 payload, or None if malformed/truncated."""
    if d[:5] == b'IPS32':
        w, i = 4, 5
    elif d[:5] == b'PATCH':
        w, i = 3, 5
    else:
        return None
    out: list[tuple[int, bytes]] = []
    while True:
        if i + w > len(d):
            return None
        if (w == 3 and d[i:i + 3] == b'EOF') or (w == 4 and d[i:i + 4] == b'EEOF'):
            return out
        off = int.from_bytes(d[i:i + w], 'big')
        i += w
        if i + 2 > len(d):
            return None
        n = int.from_bytes(d[i:i + 2], 'big')
        i += 2
        if n:
            if i + n > len(d):
                return None
            b = d[i:i + n]
            i += n
        else:   # RLE run
            if i + 3 > len(d):
                return None
            b = bytes([d[i + 2]]) * int.from_bytes(d[i:i + 2], 'big')
            i += 3
        if off >= HEADER and b:
            out.append((off - HEADER, b))


def parse_pchtxt(text: str) -> tuple[str, list[tuple[int, bytes]] | None]:
    """Return (build_id, records) for a pchtxt file; records is None on any syntax error."""
    shift, le, on, bid = 0, False, False, ''
    out: list[tuple[int, bytes]] = []
    for raw in text.split('\n'):
        line = raw.strip(' \t\r')
        if not line or line.startswith(('//', '#')):
            continue
        if line.startswith('@'):
            head = line.split('//', 1)[0].strip()
            parts = head.split()
            cmd = parts[0].lower()
            if cmd == '@stop':
                break
            if cmd.startswith('@nsobid-'):
                raw_bid = head[8:].strip()
                m_bid = re.match(r'^([0-9A-Fa-f]+)$', raw_bid)
                if not m_bid:
                    return '', None
                bid = m_bid.group(1)
            elif cmd == '@flag':
                if len(parts) >= 2 and parts[1].lower() == 'offset_shift':
                    if len(parts) != 3:
                        return bid, None
                    try:
                        shift = int(parts[2], 0)
                    except ValueError:
                        return bid, None
            elif cmd == '@little-endian':
                le = True
            elif cmd == '@big-endian':
                le = False
            elif cmd == '@enabled':
                on = True
            elif cmd == '@disabled':
                on = False
            continue
        if not on:
            continue
        m = re.match(r'^([0-9A-Fa-f]+)[ \t]+(.*)$', line)
        if not m:
            return bid, None
        off, rest = int(m.group(1), 16), m.group(2)
        if rest.startswith('"'):
            buf, k = bytearray(), 1
            while k < len(rest) and rest[k] != '"':
                c = rest[k]
                if c == '\\' and k + 1 < len(rest):
                    k += 1
                    c = {'n': '\n', 't': '\t', 'r': '\r', '0': '\0'}.get(rest[k], rest[k])
                buf += c.encode('latin1')
                k += 1
            if k >= len(rest):
                return bid, None
            tail = rest[k + 1:].strip(' \t')
            if tail and not tail.startswith('//'):
                return bid, None
            b = bytes(buf)
        else:
            h = re.match(r'^([0-9A-Fa-f]+)[ \t]*(//.*)?$', rest)
            if not h or len(h.group(1)) % 2:
                return bid, None
            b = bytes.fromhex(h.group(1))
            if le:
                b = b[::-1]
        at = off + shift - HEADER
        if at >= 0 and b:
            out.append((at, b))
    return bid, out


def bid_match(file_hex: str, module_hex: str) -> bool:
    """True when file_hex (at least 16 hex digits) matches module_hex as a case-insensitive prefix."""
    if not HEX_BID_RE.match(file_hex) or not HEX_BID_RE.match(module_hex):
        return False
    n = min(len(file_hex), len(module_hex))
    return file_hex[:n].lower() == module_hex[:n].lower()


def fnv64(d: bytes) -> str:
    h = 0xcbf29ce484222325
    for c in d:
        h = ((h ^ c) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return f'{h:016x}'


def split_dirs(spec: str | None) -> list[str]:
    """Split a colon-separated DM_EXEFS_PATCHES value into non-empty folder paths."""
    return [d for d in (spec or '').split(':') if d]


def display_name(path: str, dirs: list[str] | None = None) -> str:
    """Short patch label for <module>.exefs.tsv and mods: logs (no host path prefix).

    Flat files keep their basename ('fast.pchtxt'); files nested under a configured patch root
    keep their relative POSIX path ('4K/E0F3....ips') so identically named build-ID files remain
    distinguishable."""
    p = Path(path).resolve()
    for d in dirs or ():
        try:
            return p.relative_to(Path(d).resolve()).as_posix()
        except ValueError:
            continue
    return os.path.basename(path)


def folder_fingerprint_inputs(spec: str | None) -> tuple[list[Path], list[tuple[str, list[str]]]]:
    """Return (patch_files, folder_entries) for build cache keys across DM_EXEFS_PATCHES folders."""
    files: list[Path] = []
    entries: list[tuple[str, list[str]]] = []
    for d in split_dirs(spec):
        if not os.path.isdir(d):
            entries.append((d, []))
            continue
        for cur, subdirs, filenames in os.walk(d):
            subdirs[:] = sorted(n for n in subdirs if not n.startswith('.'))
            visible_files = sorted(n for n in filenames if not n.startswith('.'))
            rel = os.path.relpath(cur, d)
            key = d if rel == '.' else f'{d}/{Path(rel).as_posix()}'
            entries.append((key, subdirs + visible_files))
            for n in visible_files:
                if n.lower().endswith(('.pchtxt', '.ips')):
                    p = Path(cur) / n
                    if p.is_file():
                        files.append(p)
    return files, entries


def files_for(dirs: list[str], module_bid: str) -> list[tuple[str, str, list[tuple[int, bytes]]]]:
    """Return [(path, fnv64, records)] of patch files in dirs matching module_bid, in priority order.

    Walks subdirectories deterministically (skipping hidden entries) so standard Atmosphère
    exefs_patches/<ModName>/<build ID>.ips trees work directly alongside flat folders.
    Raises Error on missing folders, folders holding a module binary, IPS files without a hex
    build-ID name, or malformed patch files targeting this module."""
    found: list[tuple[str, str, list[tuple[int, bytes]]]] = []
    for d in dirs:
        if not os.path.isdir(d):
            raise Error(f'{d}: no such ExeFS patch folder')
        for cur, subdirs, filenames in os.walk(d):
            subdirs[:] = sorted(n for n in subdirs if not n.startswith('.'))
            visible_files = sorted(n for n in filenames if not n.startswith('.'))
            mod = next((n for n in visible_files if is_module_file(n)), None)
            if mod:
                raise Error(f'{cur}: holds a module ({mod}); ExeFS code patches alongside a module binary cannot be baked safely')
            for n in visible_files:
                low = n.lower()
                if not low.endswith(('.pchtxt', '.ips')):
                    continue
                p = os.path.join(cur, n)
                if not os.path.isfile(p):
                    continue
                with open(p, 'rb') as f:
                    data = f.read()
                if low.endswith('.pchtxt'):
                    bid, recs = parse_pchtxt(data.decode('utf-8', 'replace'))
                    if not bid_match(bid, module_bid):
                        continue
                    if recs is None:
                        raise Error(f'{p}: malformed pchtxt patch file')
                else:
                    stem = n[:-4]
                    if not HEX_BID_RE.match(stem):
                        raise Error(f'{p}: IPS filename must be a hex build ID (at least 16 hex digits)')
                    if not bid_match(stem, module_bid):
                        continue
                    recs = parse_ips(data)
                    if recs is None:
                        raise Error(f'{p}: malformed IPS/IPS32 patch file')
                found.append((p, fnv64(data), recs))
    return found


def apply(img: bytearray, image_len: int, files: list[tuple[str, str, list[tuple[int, bytes]]]]) -> tuple[list[tuple[str, str, list[tuple[int, bytes]]]], set[int]]:
    """Validate all files whole and write their records into img[0:image_len].

    Raises Error on out-of-image records or conflicting writes between patches (leaving img unchanged).
    Returns (applied_files, written_byte_offsets)."""
    written: dict[int, tuple[int, str]] = {}
    for path, _h, recs in files:
        for off, b in recs:
            if off < 0 or off + len(b) > image_len:
                raise Error(f'{path}: writes +{off:#x}..+{off + len(b):#x}, past the module image ({image_len:#x})')
            for k, v in enumerate(b):
                pos = off + k
                prev = written.get(pos)
                if prev is not None and prev[0] != v:
                    raise Error(f'{path}: writes +{pos:#x}, which {prev[1]} already patched differently')
                written[pos] = (v, path)
    for _path, _h, recs in files:
        for off, b in recs:
            img[off:off + len(b)] = b
    return list(files), set(written)


def _is_prologue_seed(img: bytearray | bytes, pw: set[int], a: int) -> bool:
    w = struct.unpack_from('<I', img, a)[0]
    if w in (0xD503237F, 0xD503233F, 0xD503245F, 0xD50324DF):   # pacibsp, paciasp, bti c, bti jc
        return True
    if (w & 0xFFE07FFF) == 0xA9A07BFD:   # stp x29, x30, [sp, #-imm]!
        return True
    if (w & 0xFF8003FF) == 0xD10003FF:   # sub sp, sp, #imm followed closely by stp x29, x30, [sp, #imm]
        for step in range(4, 28, 4):
            nxt = a + step
            if nxt not in pw:
                break
            w2 = struct.unpack_from('<I', img, nxt)[0]
            if (w2 & 0xFFC07FFF) == 0xA9007BFD:
                return True
    return False


def code_words(img: bytearray | bytes, orig: bytes, written: set[int], text_end: int, md) -> tuple[set[int], set[int]]:
    """Classify patched 4-byte words in [0, text_end) into (code_offsets, data_offsets).

    Words reached by fall-through and direct branches within the patched set from hook sites (words replacing
    non-zero/non-NOP original words) or function-entry prologues are code; the rest are inline data kept between
    functions so relayout and the rewriter leave them intact."""
    pw = {a & ~3 for a in written if (a & ~3) + 4 <= text_end}
    seeds = [a for a in pw if struct.unpack_from('<I', orig, a)[0] not in (0, 0xD503201F)]
    seeds += [a for a in pw if _is_prologue_seed(img, pw, a)]
    code: set[int] = set()
    todo = list(seeds)
    while todo:
        a = todo.pop()
        if a in code or a not in pw:
            continue
        ins = next(md.disasm(bytes(img[a:a + 4]), a), None)
        if ins is None:
            continue
        code.add(a)
        m = ins.mnemonic
        if m in ('b', 'bl', 'cbz', 'cbnz', 'tbz', 'tbnz') or m.startswith('b.'):
            t = ins.op_str.rsplit('#', 1)
            if len(t) == 2:
                try:
                    todo.append(int(t[1], 16))
                except ValueError:
                    pass
        if m not in TERMINAL:
            todo.append(a + 4)
    return code, pw - code


def data_ranges(words: set[int]) -> list[tuple[int, int]]:
    """Return sorted, merged [(start, end)] byte ranges covering 4-byte word offsets."""
    out: list[list[int]] = []
    for a in sorted(words):
        if out and out[-1][1] == a:
            out[-1][1] = a + 4
        else:
            out.append([a, a + 4])
    return [(r[0], r[1]) for r in out]
