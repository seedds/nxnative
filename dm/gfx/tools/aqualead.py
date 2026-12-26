"""ALLZ, the compressed file of the Aqualead engine (El Shaddai: Ascension of the Metatron). It can wrap any of the engine's files, among them its ALAR archives (.aar).

A 12-byte header: 'ALLZ', a version byte, the base widths of a match's length, a match's distance and a run's length, then the decoded size (u32, little-endian).
The rest is one stream of bits with literal bytes between them. Bits come from the lowest of each byte up. A run of literal bytes starts at the first byte no bit has been
read from, and the unread bits of the byte before it come next after the run. A number of base width b is k one bits, a zero bit and a value of k + b bits, lowest first;
it is (2^k - 1) * 2^b plus the value. The stream repeats this until the decoded size is reached:
  - one bit: 0 when a run of literal bytes comes first, 1 when none does. Version 1 leaves out the bit in front of its first run;
  - the run: its length less 1, then its bytes;
  - a match, unless the run was the end: its distance less 1, then its length less 3. It may overlap what it writes.
Three public readers agree on this: https://github.com/Brolijah/Aqualead_LZSS (both versions), https://github.com/Venomalia/AuroraLib.Compression (version 0) and
https://github.com/aigis1000secretary/AigisToolsJS (version 1). It has not been checked against a game's file: none was at hand."""
import struct

ALLZ, ALAR = b'ALLZ', b'ALAR'
WIDTH_MAX = 24                             # a larger base width is no ALLZ header
MASK = [(1 << n) - 1 for n in range(33)]   # a number's value has at most 32 bits
AHEAD = 24                                 # bytes that hold the longest token: its flag, two numbers of up to 65 bits, and up to 7 bits before them


def decompress(data, at, limit):
    """Decode the ALLZ stream at an offset of data (bytes or a mapped file) → (the decoded bytes, the offset past the stream).
    ValueError says what is wrong with a damaged stream, or that it decodes to more than limit bytes"""
    if len(data) - at < 12 or data[at:at + 4] != ALLZ: raise ValueError('no ALLZ header')
    version, length_base, distance_base, run_base, size = struct.unpack_from('<4BI', data, at + 4)
    if version > 1: raise ValueError(f'ALLZ version {version}; 0 and 1 are known')
    if max(length_base, distance_base, run_base) > WIDTH_MAX: raise ValueError(f'invalid ALLZ base widths {length_base}, {distance_base} and {run_base}')
    if size > limit: raise ValueError(f'an ALLZ stream of {size:#x} decoded bytes, over its budget of {limit:#x}')
    out, at, done, end = bytearray(), at + 12, 0, len(data)
    bits = left = 0   # the unread bits of the last byte a bit came from, and how many
    first = version == 1

    def bad(what): return ValueError(f'{what} at {at:#x}, with {done:#x} of the {size:#x} bytes decoded')
    # The two numbers of a match and a run's length are read in line: a call for each took a third of the time
    while done < size:
        word = bits | int.from_bytes(data[at:at + AHEAD], 'little') << left
        if first: run, used, first = True, 0, False
        else: run, used = not word & 1, 1; word >>= 1
        if run:
            k = (~word & word + 1).bit_length() - 1; n = k + run_base   # k: the one bits at the low end
            if n > 32: raise bad('an ALLZ run length of too many bits')
            word >>= k + 1; run = (MASK[k] << run_base) + (word & MASK[n]) + 1; word >>= n; used += k + 1 + n
            n = max(used - left + 7 >> 3, 0); at += n; left += 8 * n - used; bits = word & MASK[left]
            if at > end or run > end - at: raise bad('the ALLZ stream ends')
            if run > size - done: raise bad(f'an ALLZ run of {run:#x} bytes passes the decoded size')
            out += data[at:at + run]; at += run; done += run
            if done == size: break
            word = bits | int.from_bytes(data[at:at + AHEAD], 'little') << left; used = 0
        k = (~word & word + 1).bit_length() - 1; n = k + distance_base
        if n > 32: raise bad('an ALLZ distance of too many bits')
        word >>= k + 1; distance = (MASK[k] << distance_base) + (word & MASK[n]) + 1; word >>= n; used += k + 1 + n
        k = (~word & word + 1).bit_length() - 1; n = k + length_base
        if n > 32: raise bad('an ALLZ match length of too many bits')
        word >>= k + 1; length = (MASK[k] << length_base) + (word & MASK[n]) + 3; word >>= n; used += k + 1 + n
        n = max(used - left + 7 >> 3, 0); at += n; left += 8 * n - used; bits = word & MASK[left]
        if at > end: raise bad('the ALLZ stream ends')
        if distance > done: raise bad(f'an ALLZ match reaches {distance - done:#x} bytes before the start')
        if length > size - done: raise bad(f'an ALLZ match of {length:#x} bytes passes the decoded size')
        start = done - distance; done += length
        out += out[start:start + length] if distance >= length else (out[start:] * (length // distance + 1))[:length]
    return bytes(out), at
