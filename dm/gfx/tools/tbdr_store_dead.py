#!/usr/bin/env python3
# Provably skippable TBDR stores: two frames of the DM_NVN_PASSDUMP data stream. Each attachment store (Store) in frame A is provably unnecessary (DontCare) if nothing reads it before that texture is next cleared
# (sample R, load as an attachment, present X). Attachments are distinguished by (texture, level, layer): clearing another level / layer does not count as clearing it;
# sample R only records the whole texture and is counted as a read (conservative). Copies / texture clears are not in the dump and cannot be seen here, so the result is an upper bound; the Z rows of DM_NVN_PASSDUMP (nvn_mtl.m) are authoritative. Lookahead runs to the end of frame B; cross-frame history reads count as "needed". Loads are not judged (that requires proving full coverage).
import collections, sys
from tbdr_common import att_bytes, parse_p_line, parse_r_line, parse_x_line


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.exit('usage: tbdr_store_dead.py <log containing PASSDUMP>')
    ev = []   # (frame, kind, pass, ser, load action, bytes, fmt, w, h, slot, (lv, plane), [first layer, end))
    with open(args[0], errors='replace') as src:
        for line in src:
            p_row = parse_p_line(line)
            if p_row is not None:
                f, p, slot, s, fmt, _w, _h, lv, sl, act, samples, area = p_row
                b = att_bytes(area, fmt, samples, slot)
                ev.append((f, 'P', p, s, act, b, fmt, *area[:2], slot, (lv, slot[0]), (sl, sl + area[2])))
                continue
            r_row = parse_r_line(line)
            if r_row is not None:
                ev.append((r_row[0], 'R', r_row[1], r_row[2], '', 0, 0, 0, 0, '', None))
                continue
            x_row = parse_x_line(line)
            if x_row is not None:
                ev.append((x_row[0], 'X', -1, x_row[1], '', 0, 0, 0, 0, '', None))
    if not ev:
        print('no [pass] rows found')
        return
    FA = min(e[0] for e in ev)
    tot = save = nst = nsave = load_b = 0
    rows = collections.Counter()
    for i, e in enumerate(ev):
        if e[0] != FA or e[1] != 'P':
            continue
        nst += 1
        tot += e[5]
        if e[4] == 'load':
            load_b += e[5]
        need = False
        for g in ev[i + 1:]:
            if g[3] != e[3]:
                continue
            if g[1] == 'P' and g[2] == e[2]:
                continue          # the remaining attachment rows of the same pass
            if g[1] in ('R', 'X'):
                need = True
                break
            if g[1] == 'P':
                lo, hi = e[11]
                start, end = g[11]
                if g[10] != e[10] or end <= lo or start >= hi:
                    continue      # different mip, plane or disjoint layers
                if g[4] == 'dontcare':
                    continue      # an unused plane skips both load and store, preserving the earlier contents
                if g[4] == 'clear' and (start > lo or end < hi or g[7] < e[7] or g[8] < e[8]):
                    continue      # only a clear covering the full area and every layer can kill the store
                need = g[4] == 'load'
                break
        if not need:
            save += e[5]
            nsave += 1
            rows[(e[9][0], e[6], e[7], e[8])] += e[5]
    pct = 100 * save / tot if tot else 0
    print(f'frame {FA}: attachment stores {nst}, {tot / 1e6:.1f} MB; provably unneeded {nsave}, {save / 1e6:.1f} MB ({pct:.0f}%); attachment loads {load_b / 1e6:.1f} MB (not judged)')
    for k, v in rows.most_common(10):
        kind = 'depth' if k[0] in ('d', 's') else 'color'
        print(f'  {kind} fmt{k[1]} {k[2]}x{k[3]}: {v / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
