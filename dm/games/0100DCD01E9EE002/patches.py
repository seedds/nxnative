# The first command buffer borrows the next persistent blend-state slot.
# Give it the second 1 KiB of the other buffer's 1 MiB control allocation.
# Keep that buffer's cursor at the start so both ranges stay fixed each frame.
from engine_patches import lunar_control_buffer_cursor, lunar_control_buffer_cursor_binding

MATCH_CUTS = {'main': [lunar_control_buffer_cursor]}
BINDING = lunar_control_buffer_cursor_binding
