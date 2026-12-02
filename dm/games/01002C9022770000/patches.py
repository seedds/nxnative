# SORA's allocator rounds its 0x48200000-byte capacity times 10 up to 2 MiB and passes that size to
# nn::os::AllocateAddressRegion. It initializes the tail's free ranges from the same computed size,
# so reducing the multiplier leaves the allocator's capacity intact and bounds the tail to the reservation.
# At 2.75 times, the region is 3.10 GiB. There is room for it after the SDK's 62 MiB node area in this
# profile's 3.375 GiB iPhone alias region. The Mac loader restores the original multiplier.
reservation = 'SORA allocator reservation multiplier for the iPhone alias region'
MATCH_CUTS = {'main': [{
    'name': reservation,
    'size': 0x290,
    'fingerprints': ['6f84eee462402ce4a0556d68e64c6864c39aab9aff36b1e25dec94e101ed79e1',
                     '1cdc9e4a194380511987cb7d1ed6d0719f4b4311d594a0c6a011abc55fab6d3f'],
    # 1.0.6: initializer at main+0x575d5c, call to AllocateAddressRegion at main+0x575e08.
    # 1.0.6.1 (v393216, main 6656ba1b…): the same initializer at main+0x57466c (0x290 bytes, the cut at +0x88), fingerprint taken with nso_match.py recipe
    # on the build's main; locate() finds exactly this one function in it (2026-12-02).
    'cuts': [(0x88, '0090641e', '00d0601e', 'SORA allocator: fmov d0,#10.0 → fmov d0,#2.75')],
    'alias_only': True,
}]}

BINDING = [
    {'what': reservation, 'now': 'game', 'goal': 'engine', 'purpose': 'address space',
     'why': "the matched SORA initializer computes both the SDK reservation and its free ranges from this size",
     'blocked': "sharing the cut requires checking the resulting address layout on other SORA titles",
     'checked': 'Switch 1.0.6 initializer and iPhone-layout boot on Mac; 1.0.6.1 (main 6656ba1b…) initializer at main+0x57466c, nso_match locate() unique, iPhone-layout address regions check on Mac (3.10 GB within 3.38 GB) and iPhone 18 Pro Max boot into play (2026-12-02)'},
]
