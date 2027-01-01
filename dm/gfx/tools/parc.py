"""Shader members of Ryu Ga Gotoku's version 2 PARC archives."""

import re
import struct

SHADER_EXTENSIONS = (b'.cso', b'.fxo', b'.pso', b'.vso')
EFFECT_MAGICS = (b'GSFX4', b'GSFX5')
SHADER_MAGICS = EFFECT_MAGICS + (b'GSCS4', b'GSPS4', b'GSVS4', b'GSCS5', b'GSPS5', b'GSVS5')
SLLZ_HEADER = re.compile(b'SLLZ[\x00\x01]\x01(?:\x10\x00|\x00\x10)')


def archive_endian(header):
    if len(header) >= 12 and header[:5] == b'PARC\x02' and header[5] in (0, 1):
        endian = ('<', '>')[header[5]]
        if struct.unpack_from(endian + 'I', header, 8)[0] == 0x20001:
            return endian
    return None


def sllz_v1(data, expected):
    if len(data) < 16 or data[:4] != b'SLLZ' or data[4] > 1 or data[5] != 1:
        raise ValueError('invalid SLLZ v1 header')
    header, raw, stored = struct.unpack_from(('<', '>')[data[4]] + 'HII', data, 6)
    # A literal consumes one byte, and a two-byte reference emits at most 18.
    if header != 16 or raw != expected or stored != len(data) or raw > 9 * (stored - header):
        raise ValueError('invalid SLLZ member sizes')
    out = bytearray()
    pos = header
    flags, bits = 0, 0
    while len(out) < raw:
        if not bits:
            if pos >= stored:
                raise ValueError('truncated SLLZ flags')
            flags, bits = data[pos], 8
            pos += 1
        copy = flags & 0x80
        flags <<= 1
        bits -= 1
        # The next flag byte precedes the eighth token of the current group.
        if not bits:
            if pos >= stored:
                raise ValueError('truncated SLLZ flags')
            flags, bits = data[pos], 8
            pos += 1
        if pos + (2 if copy else 1) > stored:
            raise ValueError('truncated SLLZ token')
        if copy:
            token = data[pos] | (data[pos + 1] << 8)
            distance, count = (token >> 4) + 1, (token & 15) + 3
            if distance > len(out) or len(out) + count > raw:
                raise ValueError('invalid SLLZ back-reference')
            start = len(out) - distance
            run = out[start:start + min(distance, count)]
            out.extend((run * ((count + len(run) - 1) // len(run)))[:count])
            pos += 2
        else:
            out.append(data[pos])
            pos += 1
    if pos != stored:
        raise ValueError('unused SLLZ payload bytes')
    return bytes(out)


def shader_members(stream, header):
    """Read the name and file tables, then seek to shader members only."""
    endian = archive_endian(header)
    if endian is None:
        return
    if len(header) < 32:
        raise ValueError('truncated PARC header')
    directories, directory_table, files, file_table = struct.unpack_from(endian + '4I', header, 16)
    names_start = 32 + directories * 64
    names_end = names_start + files * 64
    table_end = file_table + files * 32
    size = stream.seek(0, 2)
    if not names_end <= directory_table <= file_table or directory_table + directories * 32 > file_table or table_end > size:
        raise ValueError('invalid PARC table bounds')
    stream.seek(names_start)
    names = stream.read(files * 64)
    if len(names) != files * 64:
        raise ValueError('truncated PARC names')
    for index in range(files):
        name = names[index * 64:(index + 1) * 64].split(b'\0', 1)[0]
        if not name.lower().endswith(SHADER_EXTENSIONS):
            continue
        stream.seek(file_table + index * 32)
        entry = stream.read(32)
        if len(entry) != 32:
            raise ValueError('truncated PARC file entry')
        flags, raw, stored, low, _, high = struct.unpack_from(endian + '6I', entry)
        offset = low | ((high & 15) << 32)
        if offset < table_end or stored > size - offset:
            raise ValueError('invalid PARC member bounds')
        stream.seek(offset)
        data = stream.read(stored)
        if len(data) != stored:
            raise ValueError('truncated PARC member')
        yield name.decode('cp932', 'replace'), offset, sllz_v1(data, raw) if flags & 0x80000000 else data


def embedded_shaders(image):
    """The same SLLZ members also occur as standalone streams in the executable."""
    end = 0
    for match in SLLZ_HEADER.finditer(image):
        start = match.start()
        if start < end or start + 16 > len(image):
            continue
        raw, stored = struct.unpack_from(('<', '>')[image[start + 4]] + 'II', image, start + 8)
        if not 16 <= stored <= len(image) - start:
            continue
        try:
            data = sllz_v1(image[start:start + stored], raw)
        except ValueError:
            continue
        end = start + stored
        if data.startswith(SHADER_MAGICS):
            yield start, data
