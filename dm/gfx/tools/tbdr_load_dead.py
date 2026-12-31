#!/usr/bin/env python3
# Candidates for skippable TBDR loads: the P (attachment) and D (first-draw features of a pass) rows of DM_NVN_PASSDUMP. Conditions for a color attachment load to be a candidate:
# the first draw is a single-instance triangle / quad / strip with 3–6 vertices, scissor and viewport cover the whole target, the attachment is not blended and has a full write mask, depth test off or ALWAYS, stencil off.
# Whether coverage is truly fullscreen depends on the vertex shader; candidates must still be confirmed by a sentinel color experiment (change the load into a clear to the sentinel color and compare the final image).
import collections, sys
from tbdr_common import att_bytes, parse_d_line, parse_p_line

ALWAYS = 8


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.exit('usage: tbdr_load_dead.py <log containing PASSDUMP>')
    P = collections.defaultdict(list)
    D = {}
    FA = None
    with open(args[0], errors='replace') as src:
        for line in src:
            p_row = parse_p_line(line)
            if p_row is not None:
                f, p, slot, s, fmt, _w, _h, _lv, _sl, act, samples, area = p_row
                if FA is None:
                    FA = f
                if f == FA:
                    P[p].append((slot, s, fmt, act, att_bytes(area, fmt, samples, slot), area[2]))
                continue
            d_row = parse_d_line(line)
            if d_row is not None and FA is not None and d_row[0] == FA:
                D[d_row[1]] = d_row[2]
    if FA is None:
        print('no [pass] P rows found')
        return
    tot = cand = 0
    rows = []
    for p, atts in P.items():
        for slot, s, fmt, act, b, layers in atts:
            if act != 'load':
                continue
            tot += b
            d = D.get(p)
            why = []
            if layers > 1:
                why.append('layer coverage unknown')
            if not d:
                why.append('no draw')
            else:
                W, H = d['tgt']
                if d['prim'] not in (4, 5, 7) or not 3 <= d['vc'] <= 6 or d['inst'] > 1:
                    why.append('not one fullscreen primitive')
                if d['sc'] != (0, 0, W, H):
                    why.append('scissor not fullscreen')
                if d['vp'][:2] != (0, 0) or d['vp'][2] < W or d['vp'][3] < H:
                    why.append('viewport not fullscreen')
                if slot in ('d', 's', 'ds'):
                    why.append('depth load (not judged)')
                else:
                    i = int(slot[1:])
                    if d['blend'] >> i & 1:
                        why.append('blend')
                    if (d['wm'] >> (4 * i)) & 0xf != 0xf:
                        why.append('partial write mask')
                if d['dt'] and d['df'] != ALWAYS:
                    why.append('depth test')
                if d['st']:
                    why.append('stencil test')
            if not why:
                cand += b
            rows.append((p, slot, s, fmt, b, 'candidate' if not why else '/'.join(why)))
    pct = 100 * cand / tot if tot else 0
    print(f'frame {FA}: attachment loads {tot / 1e6:.1f} MB; candidates (fullscreen first draw, no dependency) {cand / 1e6:.1f} MB ({pct:.0f}%)')
    for k, v in collections.Counter(r[5] for r in rows).most_common():
        print(f'  {k:<28s} {v:3d} loads  {sum(r[4] for r in rows if r[5] == k) / 1e6:.1f} MB')
    for r in rows:
        if r[5] == 'candidate':
            print(f'  candidate pass {r[0]} {r[1]} ser={r[2]} fmt{r[3]} {r[4] / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
