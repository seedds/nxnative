"""Find `ldrb wN,[xM,#OFF]` followed within 4 instructions by tbz/tbnz wN,#BIT (or and/tst #mask).
usage: scan_bit.py image OFF BIT"""
import sys, struct, capstone
img = open(sys.argv[1], 'rb').read()
OFF = int(sys.argv[2], 16); BIT = int(sys.argv[3])
md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
END = 0x5922000
want = 0x39400000 | ((OFF & 0xfff) << 10)  # LDRB (unsigned imm) Wt, [Xn, #OFF]
n = 0
for off in range(0, END, 4):
    w = struct.unpack_from('<I', img, off)[0]
    if (w & 0xfffffc00) != want: continue
    rt = w & 31
    for j in range(1, 5):
        w2 = struct.unpack_from('<I', img, off + 4 * j)[0]
        # tbz/tbnz: 0x36000000 / 0x37000000, b5=0, b40 = bit, Rt
        if (w2 & 0xfe000000) in (0x36000000,) or (w2 & 0x7e000000) == 0x36000000:
            if (w2 & 31) == rt and ((w2 >> 19) & 31) == BIT and not (w2 >> 31):
                ins = next(md.disasm(img[off + 4 * j:off + 4 * j + 4], off + 4 * j))
                print('%#x ldrb w%d,[..,#%#x] ; %#x %s %s' % (off, rt, OFF, ins.address, ins.mnemonic, ins.op_str))
                n += 1
                break
print('total', n)
