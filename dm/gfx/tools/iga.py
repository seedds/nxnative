"""Shader members of an Alchemy IGA v12 or v13 archive (same layout, only the version differs).

The name table pairs physical and virtual names. Use the virtual names to
select shader IGZs so even a multi-gigabyte update archive is read by index.
Each LZMA member has its own sector offset table for independent 32 KiB blocks.
"""
import lzma
import struct


MAGICS = (b'IGA\x1a\x0c\0\0\0', b'IGA\x1a\x0d\0\0\0')   # v12: Crash Bandicoot N. Sane Trilogy; v13: Crash Team Racing Nitro-Fueled
HEADER = struct.Struct('<8s8IQ2I')
ENTRY = struct.Struct('<4I')
BLOCK = 0x8000


def shader_members(file, label):
    file.seek(0, 2)
    size = file.tell()

    def read_at(offset, count, limit):
        if not 0 <= offset <= limit or not 0 <= count <= limit - offset:
            raise ValueError(f'{label}: IGA read outside its section at {offset:#x}, {count} bytes')
        file.seek(offset)
        data = file.read(count)
        if len(data) != count:
            raise ValueError(f'{label}: short IGA read at {offset:#x}')
        return data

    magic, toc_size, count, sector, _, _, large, medium, small, names_at, names_size, _ = HEADER.unpack(read_at(0, HEADER.size, size))
    table_at = count * (4 + ENTRY.size)
    table_end = table_at + 4 * large + 2 * medium + small
    if magic not in MAGICS or not sector or sector & (sector - 1) or not table_end <= toc_size <= names_at - HEADER.size or names_size < 4 * count:
        raise ValueError(f'{label}: invalid IGA table layout')
    toc = read_at(HEADER.size, toc_size, names_at)
    names = read_at(names_at, names_size, size)

    for i in range(count):
        name_at, = struct.unpack_from('<I', names, 4 * i)
        if not 4 * count <= name_at < names_size:
            raise ValueError(f'{label}: IGA name {i} is outside the name table')
        physical_end = names.index(b'\0', name_at)
        virtual_end = names.index(b'\0', physical_end + 1)
        name = names[physical_end + 1:virtual_end].replace(b'\\', b'/')
        path = name.lower()
        if not path.startswith(b'shaders/') or not path.endswith(b'.igz'):
            continue
        name = name.decode('utf-8')
        offset, _, length, info = ENTRY.unpack_from(toc, count * 4 + i * ENTRY.size)
        if not HEADER.size + toc_size <= offset <= names_at or offset % sector:
            raise ValueError(f'{label}/{name}: invalid IGA member offset {offset:#x}')
        if info >> 28 == 0xf:
            yield name, read_at(offset, length, names_at)
            continue
        if info >> 28 != 2:
            raise ValueError(f'{label}/{name}: unsupported IGA compression {info >> 28}')

        sectors = (length + sector - 1) // sector
        if sectors <= 0x7f:
            start, count_blocks, fmt = table_at + 4 * large + 2 * medium, small, 'B'
        elif sectors <= 0x7fff:
            start, count_blocks, fmt = table_at + 4 * large, medium, 'H'
        else:
            start, count_blocks, fmt = table_at, large, 'I'
        block_entry = struct.Struct('<' + fmt)
        flag = 1 << (8 * block_entry.size - 1)
        first = info & 0x0fffffff
        blocks = (length + BLOCK - 1) // BLOCK
        if first + blocks >= count_blocks:
            raise ValueError(f'{label}/{name}: IGA block index exceeds its table')

        data = bytearray()
        for block in range(blocks):
            entry, next_entry = struct.unpack_from('<' + fmt * 2, toc, start + (first + block) * block_entry.size)
            at = offset + (entry & ~flag) * sector
            end = offset + (next_entry & ~flag) * sector
            if not at < end <= names_at:
                raise ValueError(f'{label}/{name}: invalid IGA block {block} extent')
            want = min(BLOCK, length - len(data))
            if entry & flag:
                packed, props, dictionary = struct.unpack('<IBI', read_at(at, 9, end))
                stream = read_at(at + 9, packed, end)
                # A block has no history from earlier blocks. Cap the raw LZMA dictionary at its output size.
                decoder = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[{
                    'id': lzma.FILTER_LZMA1, 'lc': props % 9, 'lp': props // 9 % 5,
                    'pb': props // 45, 'dict_size': min(dictionary, BLOCK),
                }])
                # The member length and block index delimit the usable bytes. Some streams also encode padding.
                decoded = decoder.decompress(stream, max_length=want)
                if len(decoded) != want:
                    raise ValueError(f'{label}/{name}: IGA block {block} decoded to {len(decoded)} bytes, expected {want}')
            else:
                decoded = read_at(at, want, end)
            data.extend(decoded)
        yield name, bytes(data)
