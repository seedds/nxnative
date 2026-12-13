# The first command buffer borrows the next persistent blend-state slot.
# Give it the second 1 KiB of the other buffer's 1 MiB control allocation.
# Keep that buffer's cursor at the start so both ranges stay fixed each frame.
CUTS = {'339936de341db6d2b7af51796e455c0d': [
    (0x159330, '08e943f9', '08f143f9', 'load the control-only cursor instead of the state cursor'),
    (0x15934c, '010100f9', '21001091', 'add x1, x1, #0x400 instead of storing back the aligned cursor'),
]}

BINDING = [
    {'what': 'separate NVN control memory from persistent blend states', 'now': 'build', 'goal': 'game',
     'purpose': 'rendering', 'checked': '1.0.3 allocation and recording disassembly and a write watch on the overwritten blend state',
     'why': 'the game passes overlapping ranges. Matching the recording function alone cannot establish the size and exclusive use of the second allocation.'},
]
