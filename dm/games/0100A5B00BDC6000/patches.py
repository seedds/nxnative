# Work around BaseEngine lowercasing its completed path before nn::fs::OpenFile.
# The Nintendo Switch RomFS ships three mixed-case paths (two font files and
# the loading icon). Keep the original byte after the game's backslash fixup.
preserve_path_case = 'Preserve path case in BaseEngine file opens'

CUTS = {
    '8caad5a4e142d2b8ebc1811b5af05125': [
        (0x1118D84, '606a3538', '1f2003d5', preserve_path_case),
    ],
}

MATCH_CUTS = {'main': [{
    'name': preserve_path_case,
    'size': 0xEC,
    'fingerprints': [
        '9bf4165fdd81d1347e736125d57320d26320f5fea229ec64a0a3ee7085a63771',  # 1.0.3_5
        '312c760d96eb3b1dccb99b632903f24580f2ae42d5bb17da56c80c91ea5a3784',  # 1.0.0
    ],
    'cuts': [(0xC4, '606a3538', '1f2003d5', preserve_path_case)],
}]}

BINDING = [{
    'what': preserve_path_case, 'now': 'game', 'goal': 'game', 'purpose': 'runtime',
    'why': 'the game packages mixed-case resources while its path helper lowercases them before a case-sensitive RomFS lookup',
    'checked': '1.0.3_5 file-open trace and Mac boot; 1.0.0 and 1.0.3_5 RomFS manifests and normalizer disassembly',
}]
