"""Disassemble the screen-shape stub caves in a rewritten main.
usage: chk_stubs.py <main.patched.bin> <patch area size in bytes>
The patch area is the last <size> bytes of the file and runs at -0x2000000 (as the rewriter lays it out).
Each site holds a `b` into the area; this follows it and prints the cave."""
import sys, struct, capstone
n = open(sys.argv[1], 'rb').read(); PATCH = int(sys.argv[2], 0)
md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
pbase = len(n) - PATCH   # file position of the patch area, which runs at -0x2000000
SITES = [(0x33a751c, 12),   # r.SetRes sink
         (0x293218c, 9),    # projection: bConstrainAspectRatio test
         (0x29321b4, 9),    # projection: axis constraint (Maintain-X)
         (0x4384004, 40),   # CreateMovieScreen: band anchors + world rendering off
         (0x4384044, 20),   # RemoveMovieScreen: world rendering on
         (0x331a678, 16)]   # UWorld::BeginPlay safety net
for site, cnt in SITES:
    w = struct.unpack_from('<I', n, site)[0]
    imm = w & 0x3ffffff; imm = imm - (1 << 26) if imm >> 25 else imm
    t = site + imm * 4
    fp = pbase + (t + 0x2000000)
    print('== site %#x -> %#x (file %#x)' % (site, t, fp))
    for i in md.disasm(n[fp:fp + cnt * 4], t):
        print('   %#x %s %s' % (i.address, i.mnemonic, i.op_str))
