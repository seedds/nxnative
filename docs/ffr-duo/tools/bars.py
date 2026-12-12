"""Dark-row measure: count rows at top/bottom whose max channel value <= 8."""
import sys
import numpy as np
from PIL import Image
for p in sys.argv[1:]:
    a = np.asarray(Image.open(p).convert('RGB')).astype(int)
    rowmax = a.max(axis=(1, 2))
    top = 0
    while top < len(rowmax) and rowmax[top] <= 8: top += 1
    bot = 0
    while bot < len(rowmax) and rowmax[-1 - bot] <= 8: bot += 1
    colmax = a.max(axis=(0, 2))
    left = 0
    while left < len(colmax) and colmax[left] <= 8: left += 1
    print('%s %dx%d top %d bottom %d left %d mean %.1f' % (p.split('/')[-1], a.shape[1], a.shape[0], top, bot, left, a.mean()))
