from nso_asm import ADDI, ADRP, B, BEQ, BL, CBNZW, MOVX

# BaseEngine lowercases paths before a case-sensitive RomFS lookup. Skip that
# loop for the three paths already spelled exactly as they are in this RomFS.
# Other paths still need the loop, including the first battle's BATTLE/scene.bin.
_name = 'Preserve the three mixed-case RomFS paths in BaseEngine file opens'
_mixed_case_paths = (
    b'rom://ff7/font/TBGoPro_Regular.fnt\0',
    b'rom://ff7/font/TBGoPro_Regular_0.png\0',
    b'rom://ff7/workingdir/data/png/doingSomethingIcon.png\0',
)


def preserve_path_case(ctx):
    site = ctx.base + 0x84
    epilogue = ctx.base + 0xDC
    ctx.site(site, 'f5031faa')  # mov x21, xzr
    start = ctx.here()
    matched = start + (4 * len(_mixed_case_paths) + 2) * 4
    compare = matched + 4
    literal = compare + 7 * 4
    for path in _mixed_case_paths:
        ctx.emit(ADRP(10, ctx.here(), literal))
        ctx.emit(ADDI(10, 10, literal & 0xFFF))
        ctx.emit(BL(ctx.here(), compare))
        ctx.emit(BEQ(ctx.here(), matched))
        literal += len(path)

    ctx.emit(MOVX(21, 31))  # replay the loop initializer, keeping the first byte in w8
    ctx.emit(B(ctx.here(), site + 4))
    assert ctx.here() == matched
    ctx.emit(B(ctx.here(), epilogue))

    # x19 points to the completed path and the epilogue restores the saved LR.
    assert ctx.here() == compare
    ctx.emit(MOVX(9, 19))
    loop = ctx.here()
    ctx.emit(0x3840152B)  # ldrb w11, [x9], #1
    ctx.emit(0x3840154C)  # ldrb w12, [x10], #1
    ctx.emit(0x6B0C017F)  # cmp w11, w12
    ctx.emit(BEQ(ctx.here(), ctx.here() + 8) | 1)  # b.ne ret
    ctx.emit(CBNZW(11, ctx.here(), loop))
    ctx.emit(0xD65F03C0)  # ret, with Z set only on a match through the NUL

    assert ctx.here() == literal - sum(map(len, _mixed_case_paths))
    strings = b''.join(_mixed_case_paths)
    for offset in range(0, len(strings), 4):
        ctx.emit(int.from_bytes(strings[offset:offset + 4], 'little'))
    ctx.put(site, [B(site, start)], _name)


MATCH_STUBS = {'main': [{
    'name': _name,
    'size': 0xEC,
    'fingerprints': [
        '9bf4165fdd81d1347e736125d57320d26320f5fea229ec64a0a3ee7085a63771',  # 1.0.3_5
        '312c760d96eb3b1dccb99b632903f24580f2ae42d5bb17da56c80c91ea5a3784',  # 1.0.0
    ],
    'stub': preserve_path_case,
}]}

BINDING = [{
    'what': _name, 'now': 'game', 'goal': 'game', 'purpose': 'runtime',
    'why': 'the game packages mixed-case resources while its path helper lowercases them before a case-sensitive RomFS lookup',
    'checked': '1.0.0 and 1.0.3_5 RomFS manifests and normalizer disassembly; 1.0.3_5 file-open traces for the font, icon and first battle',
}]
