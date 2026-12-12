"""List bl/b callers of given targets and 8-byte data pointers equal to them."""
import sys, struct
img = open(sys.argv[1], 'rb').read()
targets = [int(t, 16) for t in sys.argv[2:]]
TEXT_END = 0x6400000
for off in range(0, TEXT_END, 4):
    w = struct.unpack_from('<I', img, off)[0]
    if (w & 0x7c000000) == 0x14000000:  # b / bl
        imm = w & 0x3ffffff
        if imm & (1 << 25): imm -= 1 << 26
        t = off + imm * 4
        if t in targets:
            print('%s %#x -> %#x' % ('bl' if w >> 31 else 'b', off, t))
for off in range(0, len(img) - 8, 8):
    v = struct.unpack_from('<Q', img, off)[0]
    if v in targets:
        print('ptr %#x -> %#x' % (off, v))
