# Xenoblade Chronicles 2 – Nintendo Switch 2 Edition: changes to its own modules.
# Nintendo SDK module changes belong to dm/tools/sdk_patches.py.

# The heap initialiser (main+0xbd7bf0 in 3.0.1) jumps to the 16-byte wrapper (main+0xbddb40:
# mov x0,#0xf00000000; mov w1,#1; mov w2,wzr; b main+0xb78ed0) that hands Monolith's allocator
# a 60 GB address region. Both nninitStartup and nnMain call it, reserving two 60 GB ranges
# (120 GB total). The first container probes physical memory up to 8.75 GB against the 9 GB
# Switch 2 app pool, and the second commits >6 GB of live pages inside a 4 GB + 128 KB first
# arena and subsequent windows, so 4 GB containers cannot hold it. Cutting each container to
# 16 GB (movz x0, #4, lsl #32) keeps the 4 GB first arena untouched and fits two containers
# plus the node area in a 34 GiB alias region, within the 64 GiB virtual address space granted
# on iPad Pro (M4) and iPhone 16 Pro Max with increased-memory-limit (issue #3506). Marked
# alias_only so the Mac loader restores the original 60 GB instruction under its 128 GB
# Switch 2 alias region (docs/reference/memory.md).
MATCH_CUTS = {'main': [
    {'name': 'Monolith malloc region 60 GB → 16 GB', 'alias_only': True, 'size': 16,
     'fingerprints': ['fb3391aa5173a6931c18d3f97b20684269965c6626e4e53510bad547f6b45ef7'],
     'cuts': [
         (0, 'e001c0d2', '8000c0d2', 'malloc address region: 60 GB to 16 GB'),
     ]},
]}

# How general each patch is and could be (dm/tools/docs_patches.py "Binding", listed in docs/agents/game-patches.md)
BINDING = [
    {'what': 'malloc region 60 GB → 16 GB', 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'checked': '3.0.1 (v0) main 8bef68ed1eebc24bf7278040e63b83f6: unique 16-byte FDE match at 0xbddb40 across 48,532 functions',
     'why': "Monolith's own allocator calls nn::os directly twice; function-matched (alias_only MATCH_CUTS) so updates survive without build offsets and Mac restores 60 GB. The cause, iOS's 64 GiB virtual address limit, is a platform limit"},
]
