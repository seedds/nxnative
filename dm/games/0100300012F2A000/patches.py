"""Render the battle map on every Unity update."""


MATCH_CUTS = {'main': [
    {
        'name': 'Advance Wars battle map renders at 60 fps',
        # AW.HelperMethods.SetFPSTarget already sets Unity's target to 60 and vSyncCount to 1.
        # In the map mode it passes 2 to OnDemandRendering.renderFrameInterval. Use the
        # same interval of 1 as its other branch, leaving Unity's update cadence alone.
        'size': 0xa8,
        'fingerprints': ['6094c43266925c928d1ba2c069402e106fd7f2759fd6a7815df1d92b91342d59'],
        'cuts': [(0x70, 'e0031f32', 'e0030032', 'render each Unity update on the battle map')],
    },
]}

BINDING = [
    {'what': 'Advance Wars battle map renders at 60 fps', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'checked': '1.0.0 selector disassembly, stock and patched Troop Orders on Mac, rewrite with a synthetic build ID',
     'why': 'Advance Wars chooses to render every second Unity update in its map mode. The host sees a one-refresh present interval, and Unity honors the requested render interval.'},
]
