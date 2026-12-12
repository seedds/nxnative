"""Contact sheet: sheet.py out.png cols width img... (labels with file name)."""
import sys
from PIL import Image, ImageDraw
out, cols, w = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]); ps = sys.argv[4:]
ims = [Image.open(p).convert('RGB') for p in ps]
h = max(int(i.height * w / i.width) for i in ims)
rows = (len(ims) + cols - 1) // cols
S = Image.new('RGB', (cols * (w + 4), rows * (h + 22)), (255, 0, 255))
d = ImageDraw.Draw(S)
for k, (p, i) in enumerate(zip(ps, ims)):
    x, y = (k % cols) * (w + 4), (k // cols) * (h + 22)
    S.paste(i.resize((w, int(i.height * w / i.width))), (x, y + 22))
    d.text((x + 4, y + 4), p.split('/')[-1], fill=(255, 255, 255))
S.save(out)
