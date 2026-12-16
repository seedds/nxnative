"""Native fullscreen canvas capacities for Ocarina of Time 1.1.1 (docked, 16:9).

Only the render-target heap and its Graphics parent need an overlay. The
display update changes the active size in game, leaving Bootup intact.
"""
BUILD = 'e0f3ccfaf50065ae4ea01eb5aeb13b1a'
STOCK_WIDTH = 2560
SCENE_WIDTH = 1920
MAX_UPSCALE = 3  # largest agl_ndsr_vr_light network
HEAP = 'System/HeapSize/Product.Nin_Ounce_NVN2.HeapDef.byml.zs'
DIGEST = '83329493aafbf6dacfc2106d05487f6022693f3268b7a92058b8ec41fa458bff'

# Window texture width, extra pool MiB, DynamicTextureAllocatorMem and Graphics
# sizes in KiB. The 5K pool budgets for the increased area and AglFrame.
CAPACITIES = ((3840, 1600, 1249280, 2473984), (5120, 3000, 2220032, 3908608))
FILES = {
    f'{width}/{HEAP}': (HEAP, DIGEST, ((0xa54, 312320, targets), (0xaf8, 861184, graphics)))
    for width, _, targets, graphics in CAPACITIES
}
