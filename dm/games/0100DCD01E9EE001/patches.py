# The first command buffer borrows the next persistent blend-state slot.
# Give it the second 1 KiB of the other buffer's 1 MiB control allocation.
# Keep that buffer's cursor at the start so both ranges stay fixed each frame.
CUTS = {'13ce09432baf2ce0930f29201cd2556f': [
    (0x184a60, '081d45f9', '082545f9', 'load the control-only cursor instead of the state cursor'),
    (0x184a7c, '010100f9', '21001091', 'add x1, x1, #0x400 instead of storing back the aligned cursor'),
]}

BINDING = [
    {'what': 'separate NVN control memory from persistent blend states', 'now': 'build', 'goal': 'game',
     'purpose': 'rendering', 'checked': '1.0.3 allocation and recording disassembly and a write watch on the overwritten blend state',
     'why': 'the game passes overlapping ranges. Matching the recording function alone cannot establish the size and exclusive use of the second allocation.'},
]
