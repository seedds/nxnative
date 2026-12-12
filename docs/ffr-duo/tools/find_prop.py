"""Find UE reflection params for a property name: its string, 8-byte pointers to it, and dump the
words after each pointer (FPropertyParamsBase layout) plus a disassembly of any code pointer there."""
import sys, struct, capstone
img = open(sys.argv[1], 'rb').read()
md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
for name in sys.argv[2:]:
    s = name.encode() + b'\0'
    pos = 0; locs = []
    while True:
        p = img.find(s, pos)
        if p < 0: break
        if p == 0 or img[p - 1] == 0: locs.append(p)
        pos = p + 1
    print('==', name, [hex(x) for x in locs])
    for l in locs:
        pat = struct.pack('<Q', l)
        q = 0
        while True:
            r = img.find(pat, q)
            if r < 0: break
            if r % 8 == 0:
                words = struct.unpack_from('<8Q', img, r)
                print('  ref %#x:' % r, ' '.join('%x' % w for w in words))
                for w in words[1:]:
                    if 0x1000 < w < 0x5922000:
                        print('    code? %#x:' % w, '; '.join('%s %s' % (i.mnemonic, i.op_str) for i in md.disasm(img[w:w + 16], w)))
            q = r + 1
