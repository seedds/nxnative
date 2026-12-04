"""Timing and render-thread synchronization for Japanese Peace Walker HD Edition."""
from engine_patches import (peace_walker_60_fps, peace_walker_60_fps_binding,
                            peace_walker_render_thread_sync, peace_walker_render_thread_sync_binding)

MATCH_CUTS = {'main': [peace_walker_60_fps]}
MATCH_STUBS = {'main': [peace_walker_render_thread_sync]}
BINDING = peace_walker_render_thread_sync_binding + peace_walker_60_fps_binding
