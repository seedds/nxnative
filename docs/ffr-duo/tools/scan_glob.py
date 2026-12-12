"""Find code that references the window-size globals (width 0x77c61a8, height 0x77c61b0)
either directly (adrp 0x77c6000 + #0x1a8/#0x1b0) or through GOT 0x7768de0/0x7768de8,
and report which ones STORE to them. Text segment only."""
import sys, struct, capstone
img = open(sys.argv[1], 'rb').read()
TEXT_END = int(sys.argv[2], 16) if len(sys.argv) > 2 else 0x6400000
md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
hits = []
for off in range(0, TEXT_END, 4):
    w = struct.unpack_from('<I', img, off)[0]
    if (w & 0x9f000000) != 0x90000000:
        continue  # adrp
    immlo = (w >> 29) & 3; immhi = (w >> 5) & 0x7ffff
    imm = ((immhi << 2) | immlo) << 12
    if imm & (1 << 32): imm -= 1 << 33
    page = (off & ~0xfff) + imm
    if page not in (0x77c6000, 0x7768000):
        continue
    rd = w & 31
    # look at following 12 instructions for use of rd with the right offsets
    for j in range(1, 12):
        o2 = off + 4 * j
        w2 = struct.unpack_from('<I', img, o2)[0]
        # LDR/STR (unsigned imm) 64/32-bit, add imm
        if ((w2 >> 5) & 31) != rd:
            continue
        ins = next(md.disasm(img[o2:o2 + 4], o2), None)
        if ins is None: continue
        s = ins.op_str
        if page == 0x7768000 and ('#0xde0]' in s or '#0xde8]' in s):
            hits.append((off, o2, 'GOT', ins.mnemonic, s))
        if page == 0x77c6000 and ('#0x1a8' in s or '#0x1b0' in s):
            hits.append((off, o2, 'DIRECT', ins.mnemonic, s))
for h in hits:
    print('%#x %#x %s %s %s' % h)
print('total', len(hits))
