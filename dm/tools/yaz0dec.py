"""Yaz0 decompression, item by item, for the few files a module tool reads (nro_collect.py: Breath of the Wild – Switch 2 Edition's .nro/*.snro, 3.7 MB stored).
Not in decomp.py: shader_split.py imports that, so a change there changes the shader translation chain (dmsh_chain.py). shader_split.py has its own batched decoder and yaz0.c
for whole RomFS trees; dm/tools/tests/test_split_yaz0.py checks both against one reference."""

YAZ0_MAGIC = b'Yaz0'
YAZ0_RATIO = 91   # the most one byte of a Yaz0 stream decodes to: a back-reference of 3 bytes copies at most 0x111


def yaz0(s, where=None):
    """Decode one Yaz0 stream. Group header bits from the highest: 1 = one literal byte;
    0 = a back-reference of 2 bytes {length nibble, 12-bit distance - 1}, or 3 when the nibble is 0 (the third byte + 0x12 is the length); a copy longer than its distance repeats its period.
    The caller checks the magic (YAZ0_MAGIC), as shader_split's callers do; the size is the header's at +4, big-endian. ValueError on a stream whose header promises more than
    YAZ0_RATIO allows, that ends early or that reaches before its start."""
    prefix = f'{where}: ' if where else ''
    n = int.from_bytes(s[4:8], 'big')
    if n > YAZ0_RATIO * max(0, len(s) - 16):
        raise ValueError(f'{prefix}a Yaz0 stream of {len(s)} bytes that would expand to {n} (exceeds {YAZ0_RATIO} to 1)')
    out, si = bytearray(), 16
    try:
        while len(out) < n:
            h = s[si]; si += 1
            for _ in range(8):
                if h & 0x80:
                    out.append(s[si]); si += 1
                else:
                    b1, b2 = s[si], s[si + 1]; si += 2
                    dist, ln = ((b1 & 15) << 8 | b2) + 1, b1 >> 4
                    if ln: ln += 2
                    else: ln = s[si] + 0x12; si += 1
                    st = len(out) - dist
                    if st < 0:
                        raise ValueError(f'{prefix}a Yaz0 back-reference at {si:#x} reaches {-st:#x} bytes before the start')
                    out += out[st:st + ln] if dist >= ln else (out[st:] * (ln // dist + 1))[:ln]
                if len(out) >= n: break
                h <<= 1
    except IndexError:
        raise ValueError(f'{prefix}the Yaz0 stream ends at {len(s):#x} with {len(out):#x} of its {n:#x} bytes decoded') from None
    return bytes(out[:n])
