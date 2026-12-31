# Asphalt 9: Legends (01007B000C834000): v3.2.2d (v1638400) patches.
#
# BusinessLogicAdapter::readStateFromDisk (main+0x166b690) reads save://user_state.bin and
# save://config.bin, then requires save://gamedb.bin at main+0x166c698..0x166c69c:
# - When save://gamedb.bin is absent, it logs "Failed to read gamedb from disk", discards the
#   loaded user_state and config, and leaves this->field_0x160 NULL; startup sync failure then
#   sees BusinessLogicAdapter::hasCachedOfflineData() (main+0x1671344) == 0 at main+0x2e470c and
#   shows the "No internet connection" error dialog instead of offering Offline Mode.
# - When save://gamedb.bin comes from an older game update (such as a v3.0.3a offline save),
#   its 64-bit Clara binary schema hash differs from v3.2.2d's (0x26f561d41c4ec3f0) and parsing
#   it crashes in main+0x3c9d3c4.
#
# Fall back to reading the title's built-in /business-logic/A9-business.claraproject/|/A9-business.gdb
# through this->m_fileSystem (at [this + 0x5f0], IFileSystem::openInputStream at vtable + 0x28) into
# a raw CompressedOrRawPayload whenever save://gamedb.bin is missing or has a mismatched schema hash.
from nso_asm import (
    ADDI,
    ADDR,
    ADRP,
    B,
    BL,
    BLR,
    CMPR,
    LDP,
    LDP_POST,
    LDRX,
    MOVX,
    STP,
    STP_PRE,
    STRX,
    SUBI,
)

build_v322d = 'f2a11058e7cc8b53363092dc42dd0df6'
clara_schema_v322d = 0x26F561D41C4EC3F0
builtin_gdb_size = 2458592
patch_what = 'BusinessLogicAdapter falls back to built-in A9-business.gdb when save gamedb.bin is missing or stale'


def _cbz_w(rt, frm, to):
    off = to - frm
    assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
    return 0x34000000 | (((off >> 2) & 0x7FFFF) << 5) | rt


def _cbz_x(rt, frm, to):
    return _cbz_w(rt, frm, to) | 0x80000000


def _bcond(cond, frm, to):
    off = to - frm
    assert -(1 << 20) <= off < (1 << 20) and off % 4 == 0
    return 0x54000000 | (((off >> 2) & 0x7FFFF) << 5) | cond


def _mov64(rd, val):
    return [
        0xD2800000 | (((val >> 0) & 0xFFFF) << 5) | rd,
        0xF2A00000 | (((val >> 16) & 0xFFFF) << 5) | rd,
        0xF2C00000 | (((val >> 32) & 0xFFFF) << 5) | rd,
        0xF2E00000 | (((val >> 48) & 0xFFFF) << 5) | rd,
    ]


def _v322d_stubs(ctx):
    site = 0x166C698
    ok_target = 0x166C6A0
    fail_target = 0x166C804

    fn_str_release = 0x10CA0
    fn_path_dtor = 0x32DA0
    fn_path_mount = 0x33A94
    fn_path_valid = 0x33BD0
    fn_path_split = 0x33E98
    fn_buf_init = 0x20119C0
    fn_buf_dtor = 0x2011DC0
    fn_op_new = 0x4AF7920
    fn_op_delete = 0x4AF7930

    str_builtin_gdb = 0x7634169
    got_invalid_mount = 0xA5A81D0
    got_path_vtbl = 0xA5A8828

    ctx.site(site, 'e8235039')  # ldrb w8, [sp, #0x408]

    words = []
    labels = {}
    fixups = []

    def pc():
        return start + 4 * len(words)

    def mark(name):
        labels[name] = pc()

    def emit(w):
        words.append(w)

    def emit_fix(fn, target):
        idx = len(words)
        at = pc()
        words.append(0)
        fixups.append((idx, at, fn, target))

    start = ctx.here()

    # Did save://gamedb.bin load?
    emit(0x395023E8)  # ldrb w8, [sp, #0x408]
    emit_fix(lambda at, to: _cbz_w(8, at, to), 'load_builtin')
    emit(LDRX(12, 31, 0x410 // 8))  # ldr x12, [sp, #0x410]
    emit_fix(lambda at, to: _cbz_x(12, at, to), 'load_builtin')

    # Inspect CompressedOrRawPayload { u32 type, u32 pad, ByteBuffer* payload, u64 usize }.
    emit(0xB9400188)  # ldr w8, [x12]
    emit(LDRX(9, 12, 8 // 8))  # ldr x9, [x12, #0x8]
    emit_fix(lambda at, to: _cbz_x(9, at, to), 'free_stale')
    emit(0xB940012A)  # ldr w10, [x9] (payload->size)
    emit(0x7100415F)  # cmp w10, #0x10
    emit_fix(lambda at, to: _bcond(0x3, at, to), 'free_stale')  # b.lo
    emit(ADDI(9, 9, 8))  # add x9, x9, #0x8 (&payload->data[0])
    emit(0x7100051F)  # cmp w8, #0x1 (raw uncompressed)
    emit_fix(lambda at, to: _bcond(0x0, at, to), 'check_hash')  # b.eq
    emit(0x7100091F)  # cmp w8, #0x2 (LZ4 block)
    emit_fix(lambda at, to: _bcond(0x1, at, to), 'free_stale')  # b.ne

    # LZ4 block starts with token byte whose upper nibble is the first literal run length (>= 8 for a 64-bit hash).
    emit(0x3840152A)  # ldrb w10, [x9], #0x1
    emit(0x53047D4A)  # lsr w10, w10, #4
    emit(0x7100215F)  # cmp w10, #0x8
    emit_fix(lambda at, to: _bcond(0x3, at, to), 'free_stale')  # b.lo
    emit(0x71003D5F)  # cmp w10, #0xf
    emit_fix(lambda at, to: _bcond(0x1, at, to), 'check_hash')  # b.ne

    mark('skip_ff')
    emit(0x3840152A)  # ldrb w10, [x9], #0x1
    emit(0x7103FD5F)  # cmp w10, #0xff
    emit_fix(lambda at, to: _bcond(0x0, at, to), 'skip_ff')  # b.eq

    mark('check_hash')
    emit(LDRX(10, 9, 0))  # ldr x10, [x9] (64-bit Clara schema hash)
    for w in _mov64(11, clara_schema_v322d):
        emit(w)
    emit(CMPR(10, 11))
    emit_fix(lambda at, to: _bcond(0x1, at, to), 'free_stale')  # b.ne
    emit(B(pc(), ok_target))

    mark('free_stale')
    emit(STP_PRE(19, 30, 31, -16))  # stp x19, x30, [sp, #-16]!
    emit(MOVX(19, 12))
    emit(ADDI(0, 19, 8))
    emit(BL(pc(), fn_buf_dtor))
    emit(MOVX(0, 19))
    emit(BL(pc(), fn_op_delete))
    emit(LDP_POST(19, 30, 31, 16))  # ldp x19, x30, [sp], #16
    emit(STRX(31, 31, 0x410 // 8))  # str xzr, [sp, #0x410]
    emit(0x391023FF)  # strb wzr, [sp, #0x408]

    mark('load_builtin')
    # Frame layout (0x90 bytes):
    #   [sp + 0x00..0x07] scratch u32 / ByteBuffer*
    #   [sp + 0x08..0x2f] Result<IInputStream*>
    #   [sp + 0x30..0x57] FilePath
    #   [sp + 0x60..0x8f] saved x19, x20, x22, x23, x24, x30
    emit(SUBI(31, 31, 0x90))
    emit(STP(19, 20, 31, 0x60))
    emit(STP(22, 23, 31, 0x70))
    emit(STP(24, 30, 31, 0x80))
    emit(MOVX(24, 31))  # result CompressedOrRawPayload* = NULL

    emit(LDRX(19, 21, 0x5F0 // 8))  # x19 = this->m_fileSystem (x21 = BusinessLogicAdapter*)
    emit_fix(lambda at, to: _cbz_x(19, at, to), 'epilogue')

    # Construct FilePath("/business-logic/A9-business.claraproject/|/A9-business.gdb") at sp + 0x30.
    emit(ADRP(8, pc(), got_path_vtbl))
    emit(LDRX(8, 8, (got_path_vtbl & 0xFFF) // 8))
    emit(ADDI(8, 8, 0x10))
    emit(STP(8, 31, 31, 0x30))
    emit(STP(31, 31, 31, 0x40))
    emit(ADRP(8, pc(), got_invalid_mount))
    emit(LDRX(8, 8, (got_invalid_mount & 0xFFF) // 8))
    emit(0xB9400108)  # ldr w8, [x8]
    emit(0x290A23FF)  # stp wzr, w8, [sp, #0x50]

    emit(ADRP(0, pc(), str_builtin_gdb))
    emit(ADDI(0, 0, str_builtin_gdb & 0xFFF))
    emit(ADDI(8, 31, 0))  # mov x8, sp
    emit(BL(pc(), fn_path_mount))
    emit(0xB94003E1)  # ldr w1, [sp]
    emit(0xB90057E1)  # str w1, [sp, #0x54]
    emit(0x3100043F)  # cmn w1, #0x1
    emit_fix(lambda at, to: _bcond(0x0, at, to), 'destroy_path')  # b.eq

    emit(ADDI(0, 31, 0x38))
    emit(ADRP(2, pc(), str_builtin_gdb))
    emit(ADDI(2, 2, str_builtin_gdb & 0xFFF))
    emit(BL(pc(), fn_path_split))

    emit(ADDI(0, 31, 0x30))
    emit(BL(pc(), fn_path_valid))
    emit_fix(lambda at, to: _cbz_w(0, at, to), 'destroy_path')

    # Open IInputStream* via IFileSystem::openInputStream (vtable + 0x28).
    emit(0xB90003FF)  # str wzr, [sp]
    emit(STP(31, 31, 31, 0x08))
    emit(STP(31, 31, 31, 0x18))
    emit(MOVX(0, 19))
    emit(ADDI(1, 31, 0x30))
    emit(ADDI(2, 31, 0))
    emit(ADDI(8, 31, 0x08))
    emit(LDRX(9, 19, 0))
    emit(LDRX(9, 9, 0x28 // 8))
    emit(BLR(9))

    emit(0x394023E8)  # ldrb w8, [sp, #0x8]
    emit_fix(lambda at, to: _cbz_w(8, at, to), 'free_open_err')
    emit(LDRX(20, 31, 0x10 // 8))  # x20 = IInputStream*
    emit_fix(lambda at, to: _cbz_x(20, at, to), 'destroy_path')

    # DeflateInputStream implements IInputStream (delete at +0x18, read at +0x28) without ISeekable::getSize.
    for w in _mov64(22, builtin_gdb_size):
        emit(w)

    emit(STRX(31, 31, 0))
    emit(ADDI(0, 31, 0))
    emit(MOVX(1, 22))
    emit(0x2A1F03E2)  # mov w2, wzr
    emit(BL(pc(), fn_buf_init))
    emit(LDRX(23, 31, 0))  # x23 = ByteBuffer*
    emit_fix(lambda at, to: _cbz_x(23, at, to), 'delete_stream')

    # Read full stream via IInputStream::read (vtable + 0x28).
    emit(MOVX(19, 31))  # offset = 0
    mark('read_loop')
    emit(0xCB1302C2)  # sub x2, x22, x19
    emit_fix(lambda at, to: _cbz_x(2, at, to), 'read_done')
    emit(ADDI(1, 23, 8))
    emit(ADDR(1, 1, 19))
    emit(MOVX(0, 20))
    emit(LDRX(8, 20, 0))
    emit(LDRX(8, 8, 0x28 // 8))
    emit(BLR(8))
    emit_fix(lambda at, to: _cbz_x(0, at, to), 'free_buf')
    emit(ADDR(19, 19, 0))
    emit_fix(B, 'read_loop')

    mark('read_done')
    emit(LDRX(10, 23, 8 // 8))  # first 8 bytes = Clara schema hash
    for w in _mov64(11, clara_schema_v322d):
        emit(w)
    emit(CMPR(10, 11))
    emit_fix(lambda at, to: _bcond(0x1, at, to), 'free_buf')  # b.ne

    emit(0x52800300)  # mov w0, #0x18
    emit(BL(pc(), fn_op_new))
    emit(MOVX(24, 0))
    emit(0x52800028)  # mov w8, #0x1 (raw uncompressed payload)
    emit(STRX(8, 24, 0))
    emit(STRX(23, 24, 8 // 8))
    emit(STRX(31, 24, 16 // 8))
    emit_fix(B, 'delete_stream')

    mark('free_buf')
    emit(STRX(23, 31, 0))
    emit(ADDI(0, 31, 0))
    emit(BL(pc(), fn_buf_dtor))
    emit_fix(B, 'delete_stream')

    mark('free_open_err')
    emit(0x394063E8)  # ldrb w8, [sp, #0x18]
    emit_fix(lambda at, to: _cbz_w(8, at, to), 'destroy_path')
    emit(ADDI(0, 31, 0x20))
    emit(BL(pc(), fn_str_release))
    emit_fix(B, 'destroy_path')

    mark('delete_stream')
    emit(MOVX(0, 20))
    emit(LDRX(8, 20, 0))
    emit(LDRX(8, 8, 0x18 // 8))
    emit(BLR(8))

    mark('destroy_path')
    emit(ADDI(0, 31, 0x30))
    emit(BL(pc(), fn_path_dtor))

    mark('epilogue')
    emit(MOVX(10, 24))
    emit(LDP(19, 20, 31, 0x60))
    emit(LDP(22, 23, 31, 0x70))
    emit(LDP(24, 30, 31, 0x80))
    emit(ADDI(31, 31, 0x90))
    emit_fix(lambda at, to: _cbz_x(10, at, to), 'fail_out')

    emit(STRX(10, 31, 0x410 // 8))  # str x10, [sp, #0x410]
    emit(0x52800028)  # mov w8, #0x1
    emit(0x391023E8)  # strb w8, [sp, #0x408]
    emit(B(pc(), ok_target))

    mark('fail_out')
    emit(B(pc(), fail_target))

    for idx, at, fn, target in fixups:
        words[idx] = fn(at, labels[target])
    for w in words:
        ctx.emit(w)

    ctx.put(site, [B(site, start)], patch_what)


STUBS = {build_v322d: _v322d_stubs}

BINDING = [
    {
        'what': patch_what,
        'now': 'build',
        'goal': 'game',
        'purpose': 'runtime',
        'why': (
            'BusinessLogicAdapter::readStateFromDisk requires save://gamedb.bin matching the current '
            'Clara binary schema hash before offering Offline Mode when Gameloft servers are unreachable; '
            'falling back to the built-in /business-logic/A9-business.claraproject/|/A9-business.gdb allows '
            'offline play with an existing synced user_state.bin and config.bin, including saves whose '
            'gamedb.bin came from an older update'
        ),
        'kept': (
            '3.2.2d (v1638400) is the final pre-Unite Switch 1 Asphalt 9 update verified here; a structural '
            'locator for readStateFromDisk can be added if an earlier update is registered'
        ),
        'checked': (
            'Asphalt 9: Legends 3.2.2d (v1638400) on Mac with both a missing save://gamedb.bin and a stale '
            'v3.0.3a gamedb.bin (schema 0x239c738d4741b46b vs 0x26f561d41c4ec3f0), reaching Offline Mode, '
            '3D garage, and a full Himalayas race'
        ),
    },
]
