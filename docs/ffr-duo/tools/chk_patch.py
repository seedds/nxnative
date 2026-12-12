"""Compare two rewritten mains word by word and show a few known sites.
usage: chk_patch.py <reference main.patched.bin> <new main.patched.bin>"""
import sys
o = open(sys.argv[1], 'rb').read(); n = open(sys.argv[2], 'rb').read()
print('sizes', len(o), len(n))
for a in [0x33a751c, 0x293218c, 0x29321b4, 0x4384004, 0x4384044, 0x331a678, 0x13408, 0x13414]:
    print(hex(a), o[a:a+4].hex(), n[a:a+4].hex())
d = [i for i in range(0, min(len(o), len(n)), 4) if o[i:i+4] != n[i:i+4]]
print('differing words', len(d), [hex(x) for x in d[:40]])
