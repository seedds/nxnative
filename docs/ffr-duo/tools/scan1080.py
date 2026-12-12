"""List movz/movk of 1080/720/1920/1280 (0x438/0x2d0/0x780/0x500) in a range. usage: scan1080.py <image> <hex start> <hex end>"""
import sys, struct, capstone
img = open(sys.argv[1], 'rb').read()
lo, hi = int(sys.argv[2], 16), int(sys.argv[3], 16)
md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
hits = []
for a in range(lo, hi, 4):
    w, = struct.unpack_from('<I', img, a)
    op = w & 0x7f800000; imm = (w >> 5) & 0xffff
    # movz / movk (32/64-bit) with 1080 or 0x438, or 720
    if (w & 0x1f800000) in (0x12800000,) and imm in (0x438, 0x2d0, 0x780, 0x500) and (w >> 29) & 3 in (2, 3):
        hits.append(a)
for a in hits:
    i = next(md.disasm(img[a:a + 4], a))
    print('%#x %s %s' % (a, i.mnemonic, i.op_str))
