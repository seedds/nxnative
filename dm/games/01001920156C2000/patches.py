# The bundled DXVK 1.9.1 checks a whole D3D11 feature level before creating a device.
# The host does not promise that feature level. Preserve the other predicates.
# The game uses triangle tessellation, which the Vulkan layer executes, while the
# core tessellation feature also promises paths beyond the checked route.
import struct
from nso_match import MatchError, _signed

_unsupported_dxvk_features = (
    (0x20, 'geometryShader'),
    (0x24, 'tessellationShader'),
    (0x30, 'logicOp'),
    (0x74, 'vertexPipelineStoresAndAtomics'),
    (0x90, 'shaderStorageImageWriteWithoutFormat'),
    (0xa8, 'shaderCullDistance'),
    (0xe4, 'variableMultisampleRate'),
    (0x100, 'shaderDrawParameters'),
    (0x1e0, 'transformFeedback'),
)


def _locate_dxvk_feature_predicates(module):
    img = module.image
    want = {off: name for off, name in _unsupported_dxvk_features}
    hits = []
    for start, end in module.functions.items():
        if end - start < 0x300:
            continue
        by_off = {}
        fail_targets = set()
        for p in range(start, end - 16, 4):
            w0, w1, w2, w3 = struct.unpack_from('<4I', img, p)
            if ((w0 & 0xffc003ff) == 0xb9400008
                    and w1 == 0x35000068
                    and (w2 & 0xffc003ff) == 0xb9400028
                    and (w3 & 0xff00001f) == 0x35000008):
                tgt = p + 12 + _signed((w3 >> 5) & 0x7ffff, 19) * 4
                if start <= tgt < end:
                    fail_targets.add(tgt)
                    off = ((w2 >> 10) & 0xfff) * 4
                    by_off.setdefault(off, []).append((p + 12, w3))
        if len(by_off) >= 50 and len(fail_targets) == 1 and 0x14 in by_off and 0x18 in by_off:
            if all(len(by_off.get(off, ())) == 1 for off in want):
                hits.append((start, [(by_off[off][0][0] - start, by_off[off][0][1].to_bytes(4, 'little').hex(), '1f2003d5',
                                      f'DXVK feature check: {want[off]}') for off, _ in _unsupported_dxvk_features]))
    if len(hits) != 1:
        raise MatchError(f'expected 1 DXVK feature predicate table, found {len(hits)}')
    return hits[0]


MATCH_CUTS = {'main': [
    {'name': 'DXVK D3D11 feature-level predicates', 'locate': _locate_dxvk_feature_predicates},
]}

BINDING = [
    {'what': 'DXVK D3D11 feature-level predicates', 'now': 'game', 'goal': 'engine',
     'purpose': 'runtime',
     'blocked': 'only Trails from Zero 1.5.8 verified so far (1.0.2 predates this DXVK checker); moving to engine_patches.py requires checking another DXVK title',
     'checked': 'disassembled the DXVK 1.9.1 feature checker and compared its requested and reported features for 1.5.8; 1.5.8 structural match and rewrite parity verified offline',
     'why': 'DXVK requests whole feature levels, including features absent from the Metal backend and unused on the checked route; structural matching skips unsupported predicates without hardcoding main offsets'},
]
