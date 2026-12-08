# The bundled DXVK 1.9.1 checks a whole D3D11 feature level before creating a device.
# The host does not promise that feature level. Preserve the other predicates.
# The game uses triangle tessellation, which the Vulkan layer executes, while the
# core tessellation feature also promises paths beyond the checked route.
CUTS = {'98e40ed2f1636e1012850145fda41100': [
    (0x14acc0, '28200035', '1f2003d5', 'DXVK feature check: geometryShader'),
    (0x14acd0, 'a81f0035', '1f2003d5', 'DXVK feature check: tessellationShader'),
    (0x14ad00, '281e0035', '1f2003d5', 'DXVK feature check: logicOp'),
    (0x14ae10, 'a8150035', '1f2003d5', 'DXVK feature check: vertexPipelineStoresAndAtomics'),
    (0x14ae80, '28120035', '1f2003d5', 'DXVK feature check: shaderStorageImageWriteWithoutFormat'),
    (0x14aee0, '280f0035', '1f2003d5', 'DXVK feature check: shaderCullDistance'),
    (0x14afd0, 'a8070035', '1f2003d5', 'DXVK feature check: variableMultisampleRate'),
    (0x14aff0, 'a8060035', '1f2003d5', 'DXVK feature check: shaderDrawParameters'),
    (0x14b0b0, 'a8000035', '1f2003d5', 'DXVK feature check: transformFeedback'),
]}

BINDING = [
    {'what': 'DXVK D3D11 feature-level predicates', 'now': 'build', 'goal': 'engine',
     'purpose': 'runtime', 'checked': 'disassembled the DXVK 1.9.1 feature checker and compared its requested and reported features for 1.5.8',
     'why': 'DXVK requests whole feature levels, including features absent from the Metal backend and unused on the checked route; the fixed branches apply only to this main build'},
]
