"""Glacier RPKG v2 base archives. Only MATE resources contain the material programs."""
import os
import struct

from decomp import lz4_block
from shader_binary import check, field, nvn2_ctl, nvn2_stage, red, span


def material_shaders(data, label):
    # Both the program table and its payload offsets are relative to the material body.
    base, size = field(data, '<II', 0, label)
    body = span(data, base, size, label)
    count, table = field(body, '<II', 8, label)
    for i in range(count):
        where = f'{label}#{i}'
        tag, offset, length = field(body, '<I12xII', table + i * 0x50, where)
        if tag != 0xf0f1f2f3:
            red(f'{where}: invalid MATE program tag')
        program = span(body, offset, length, where)
        nk, nc, control = field(program, '<III', 0, where)
        if control != 0x90 + nk or control + nc != length or nk < 4:
            red(f'{where}: inconsistent MATE program lengths')
        code, ctl = program[0x90:control], program[control:]
        if not nvn2_ctl(ctl) or field(ctl, '<I', 0x30, where)[0] != nc:
            red(f'{where}: invalid MATE NVN2 control section')
        stage = nvn2_stage(ctl, code)
        if not stage or (stage in ('vs', 'ps', 'hs', 'ds', 'gs') and nk < 0x80):
            red(f'{where}: invalid MATE shader stage or header')
        if why := check(where, stage, ctl, code):
            red(f'{where}: {why}')
        yield where, stage, ctl, code


def shaders(f, label):
    size = f.seek(0, os.SEEK_END)
    f.seek(13)
    count, index_size, meta_size = field(f.read(12), '<III', 0, label)
    if index_size != 20 * count or meta_size < 24 * count or 25 + index_size + meta_size > size:
        red(f'{label}: invalid RPKG index sizes')
    index, meta = f.read(index_size), f.read(meta_size)
    # Each fixed index record has a variable metadata record including its reference list.
    pos = 0
    for key, offset, packed in struct.iter_unpack('<QQI', index):
        kind, refs, raw = field(meta, '<4sI4xI8x', pos, label)
        pos += 24 + refs
        if kind != b'ETAM':
            continue
        where = f'{label}#{key:016x}.MATE'
        stored = packed or raw
        if offset < 25 + index_size + meta_size or offset + stored > size:
            red(f'{where}: material lies outside RPKG data')
        f.seek(offset)
        data = f.read(stored)
        if packed:
            data = lz4_block(data, raw, where=where)
        yield from material_shaders(data, where)
    if pos != meta_size:
        red(f'{label}: inconsistent RPKG metadata length')
