"""Render-thread synchronization for METAL GEAR SOLID: Peace Walker - Master Collection Version (Japan, Program 1, 0100C6F01C4F8001)."""
from engine_patches import peace_walker_render_thread_sync, peace_walker_render_thread_sync_binding

MATCH_STUBS = {'main': [peace_walker_render_thread_sync]}
BINDING = peace_walker_render_thread_sync_binding
