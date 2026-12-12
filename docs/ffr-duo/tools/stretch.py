"""Compare a 1920x1344 frame with a 1920x1080 baseline: stretched (resize) vs centred (pad) vs cropped-scale."""
import sys, numpy as np
from PIL import Image
a = Image.open(sys.argv[1]).convert('L'); b = Image.open(sys.argv[2]).convert('L')
A = np.asarray(a, float)
def corr(x, y):
    x = x - x.mean(); y = y - y.mean(); return (x*y).sum() / np.sqrt((x*x).sum()*(y*y).sum())
# hypothesis 1: baseline stretched to 1344 tall
s = np.asarray(b.resize((1920, 1344), Image.BILINEAR), float)
print('stretch  corr %.3f' % corr(A, s))
# hypothesis 2: baseline unscaled, centred (rows 132..1212)
B = np.asarray(b, float)
print('centred  corr %.3f (rows 132-1212)' % corr(A[132:1212], B))
# hypothesis 3: uniform scale 1.244 (cover, crop sides)
w = int(1920*1344/1080); c = np.asarray(b.resize((w, 1344), Image.BILINEAR), float); o = (w-1920)//2
print('cover    corr %.3f' % corr(A, c[:, o:o+1920]))
