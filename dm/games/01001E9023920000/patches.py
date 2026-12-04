"""SORA allocator reservation cut for Trails in the Sky 1st Chapter (Asian release)."""
from engine_patches import sora_allocator_reservation, sora_allocator_reservation_binding

MATCH_CUTS = {'main': [sora_allocator_reservation]}
BINDING = sora_allocator_reservation_binding
