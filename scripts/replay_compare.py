#!/usr/bin/env python3
# replay_compare: two lockstep runs of the same input side by side, for a regression hunt between two builds or a check that a replay repeats its recording.
# Each run is a folder with its log (run.log, or the newest *.log) and its pictures (PNGs with the frame number in the name, as DM_NVN_SHOT=<frames>:<dir>/s%d.png writes them).
# The report says where the fingerprints (DM_LOCKSTEP_FINGERPRINT lines) part, and which field parts first, and for every frame both runs have a picture of: how many pixels
# differ (any channel), with run A, run B and a map of the differing pixels, in one HTML page. Pixels are read through sips (no Python imaging package needed).
#
# Usage: python3 scripts/replay_compare.py <run A folder> <run B folder> [--out <folder>] [--names A,B]
import argparse, html, os, re, struct, subprocess, sys, tempfile

FIELDS = ['handoffs', 'seq', 'guest', 'entropy', 'pub', 'yields', 'adv']   # the fingerprint values that two runs of one input share; gpu-waits and ms are host timing


def fingerprints(log):
    out = {}
    for line in open(log, errors='replace'):
        m = re.search(r'\[lockstep\] frame (\d+) (.*)', line)
        if not m: continue
        t = m.group(2).split(); out[int(m.group(1))] = {k: t[t.index(k) + 1] for k in FIELDS if k in t}
    return out


def run_files(d):
    logs = [os.path.join(d, 'run.log')] if os.path.isfile(os.path.join(d, 'run.log')) else sorted((os.path.join(d, f) for f in os.listdir(d) if f.endswith('.log')), key=os.path.getmtime)
    if not logs: raise SystemExit(f'replay_compare: no log in {d}')
    shots = {}
    for f in os.listdir(d):
        m = re.fullmatch(r'\D*(\d+)\.png', f)
        if m: shots[int(m.group(1))] = os.path.join(d, f)
    return logs[-1], shots


def bmp(png, tmp, size=None):   # (width, height, rows of BGR bytes, top first) through sips
    out = os.path.join(tmp, f'{os.getpid()}-{abs(hash((png, size)))}.bmp')
    cmd = ['sips', '-s', 'format', 'bmp'] + (['-z', str(size[1]), str(size[0])] if size else []) + [png, '--out', out]
    if subprocess.run(cmd, capture_output=True).returncode or not os.path.isfile(out): raise SystemExit(f'replay_compare: sips cannot read {png}')
    b = open(out, 'rb').read(); os.remove(out)
    off, w, h, bpp = struct.unpack_from('<I', b, 10)[0], *struct.unpack_from('<iiHH', b, 18)[:2], struct.unpack_from('<H', b, 28)[0]
    bpx, stride, ah = bpp // 8, (w * bpp // 8 + 3) & ~3, abs(h)
    rows = [b[off + ((ah - 1 - y) if h > 0 else y) * stride: off + ((ah - 1 - y) if h > 0 else y) * stride + w * bpx] for y in range(ah)]
    return w, ah, bpx, rows


def write_bmp(path, w, h, px):   # px: rows of RGB tuples, top first; 24-bit BMP
    stride = (w * 3 + 3) & ~3
    data = bytearray()
    for row in reversed(px):
        for r, g, b in row: data += bytes((b, g, r))
        data += b'\0' * (stride - w * 3)
    hdr = b'BM' + struct.pack('<IHHI', 54 + len(data), 0, 0, 54) + struct.pack('<IiiHHIIiiII', 40, w, h, 1, 24, 0, len(data), 2835, 2835, 0, 0)
    open(path, 'wb').write(hdr + data)


def compare(pa, pb, out_dir, frame, tmp):
    """Pixels that differ in any channel at full size, and a 960-wide map: red where a block holds a differing pixel, the picture darkened elsewhere."""
    wa, ha, ba, ra = bmp(pa, tmp); wb, hb, bb, rb = bmp(pb, tmp)   # each with its own bytes per pixel (RGB or RGBA); colour only is compared
    if (wa, ha) != (wb, hb): return {'frame': frame, 'error': f'sizes differ: {wa}x{ha} and {wb}x{hb}'}
    mw = 960; scale = max(1, wa // mw); mh = ha // scale; mw = wa // scale
    blocks = set(); n = 0
    for y in range(ha):
        if ba == bb and ra[y] == rb[y]: continue
        a, b = ra[y], rb[y]
        for x in range(wa):
            if a[x * ba:x * ba + 3] != b[x * bb:x * bb + 3]: n += 1; blocks.add((y // scale, x // scale))
    _, _, bs, small = bmp(pa, tmp, (mw, mh))
    px = [[(255, 0, 0) if (y, x) in blocks else tuple(c // 3 for c in small[y][x * bs:x * bs + 3][::-1]) for x in range(mw)] for y in range(mh)]
    names = {}
    for key, src in (('a', pa), ('b', pb)):
        names[key] = f'{frame}-{key}.jpg'
        subprocess.run(['sips', '-s', 'format', 'jpeg', '-Z', str(mw), src, '--out', os.path.join(out_dir, names[key])], capture_output=True)
    mb = os.path.join(tmp, f'{frame}-map.bmp'); write_bmp(mb, mw, mh, px)
    names['map'] = f'{frame}-map.png'; subprocess.run(['sips', '-s', 'format', 'png', mb, '--out', os.path.join(out_dir, names['map'])], capture_output=True); os.remove(mb)
    return {'frame': frame, 'pixels': n, 'total': wa * ha, **names}


def main(argv):
    ap = argparse.ArgumentParser(description='two lockstep runs of the same input side by side')
    ap.add_argument('a'); ap.add_argument('b'); ap.add_argument('--out'); ap.add_argument('--names', default='A,B')
    o = ap.parse_args(argv)
    na, nb = (o.names.split(',') + ['B'])[:2]
    la, sa = run_files(o.a); lb, sb = run_files(o.b)
    out = o.out or os.path.join(o.b, 'compare'); os.makedirs(out, exist_ok=True)
    fa, fb = fingerprints(la), fingerprints(lb)
    for log, f in ((la, fa), (lb, fb)):
        if not f: raise SystemExit(f'replay_compare: no DM_LOCKSTEP_FINGERPRINT lines in {log}: was the run in lockstep?')
    common = sorted(set(fa) & set(fb)); part = next((f for f in common if fa[f] != fb[f]), None)
    first_field = next((k for k in FIELDS if fa[part].get(k) != fb[part].get(k)), None) if part is not None else None
    with tempfile.TemporaryDirectory() as tmp:
        pics = [compare(sa[f], sb[f], out, f, tmp) for f in sorted(set(sa) & set(sb))]
    if part is None: verdict = f'The fingerprints agree on all {len(common)} lines both runs have' + (f' (to frame {common[-1]}).' if common else '.')
    else: verdict = f'The fingerprints part at frame {part}: {first_field} differs first ({na} {fa[part].get(first_field)}, {nb} {fb[part].get(first_field)}); {common.index(part)} lines agree before it.'
    print(verdict)
    for p in pics: print(f"frame {p['frame']}: " + (p['error'] if 'error' in p else f"{p['pixels']} of {p['total']} pixels differ"))
    rows = ''.join(
        f"<tr><td>{p['frame']}</td><td colspan=3>{html.escape(p['error'])}</td></tr>" if 'error' in p else
        f"<tr><td>{p['frame']}<br>{p['pixels']:,} px</td><td><img src='{p['a']}'></td><td><img src='{p['b']}'></td><td><img src='{p['map']}'></td></tr>" for p in pics)
    page = f"""<!DOCTYPE html><meta charset=utf-8><title>replay_compare</title>
<style>body{{font:14px -apple-system,sans-serif;margin:24px}}table{{border-collapse:collapse}}td{{vertical-align:top;padding:4px}}img{{width:100%;max-width:480px}}</style>
<h1>{html.escape(na)} vs {html.escape(nb)}</h1><p>{html.escape(verdict)}</p>
<p>{html.escape(na)}: {html.escape(os.path.basename(la))}<br>{html.escape(nb)}: {html.escape(os.path.basename(lb))}</p>
<table><tr><th>frame</th><th>{html.escape(na)}</th><th>{html.escape(nb)}</th><th>differing pixels (red)</th></tr>{rows}</table>"""
    open(os.path.join(out, 'index.html'), 'w').write(page)
    print(f'report: {os.path.join(out, "index.html")}')
    return 0 if part is None else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
