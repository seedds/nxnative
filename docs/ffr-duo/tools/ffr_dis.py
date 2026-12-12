"""Disassemble ranges of an image. usage: ffr_dis.py <main.patched.bin> <hexoff:hexlen> [...]   e.g. 293213c:100"""
import sys, capstone
img = open(sys.argv[1], 'rb').read()
md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
sites = [(int(s.split(':')[0], 16), int(s.split(':')[1], 16)) for s in sys.argv[2:]]
for a, n in sites:
    print('== %#x' % a)
    for i in md.disasm(img[a:a + n], a):
        print('%#x %s %s %s' % (i.address, img[i.address:i.address + 4].hex(), i.mnemonic, i.op_str))
