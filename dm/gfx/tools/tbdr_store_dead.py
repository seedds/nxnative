#!/usr/bin/env python3
# Look for first-frame stores with no later read in the dump before the next clear.
# Only attachment rows identify the subresource. Keep other reads conservative across the whole texture.
# Older dumps omit texture-to-buffer copies. The host's Z rows give the actual store decisions.
import collections, sys
from tbdr_common import att_bytes, parse_buffer_attachment, parse_p_line, parse_texture_read


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.exit('usage: tbdr_store_dead.py <log containing PASSDUMP>')
    ev = []   # (frame, kind, pass, ser, load action, bytes, fmt, w, h, slot, (lv, plane), [first layer, end))
    with open(args[0], errors='replace') as src:
        buffered = set()
        for line in src:
            p_row = parse_p_line(line)
            if p_row is not None:
                f, p, slot, s, fmt, _w, _h, lv, sl, act, samples, area = p_row
                b = att_bytes(area, fmt, samples, slot)
                ev.append((f, 'P', p, s, act, b, fmt, *area[:2], slot, (lv, slot[0]), (sl, sl + area[2])))
                continue
            alias = parse_buffer_attachment(line)
            if alias is not None:
                buffered.add(alias)
                continue
            read = parse_texture_read(line)
            if read is not None:
                f, p, ser = read
                ev.append((f, 'R', p, ser, '', 0, 0, 0, 0, '', None))
    FA = min((e[0] for e in ev if e[1] == 'P'), default=None)
    if FA is None:
        print('no [pass] P rows found')
        return
    tot = save = nst = nsave = load_b = 0
    rows = collections.Counter()
    for i, e in enumerate(ev):
        if e[0] != FA or e[1] != 'P':
            continue
        nst += 1
        tot += e[5]
        if e[4] == 'load':
            load_b += e[5]
        if (e[0], e[2], 'd' if e[9] == 'ds' else e[9]) in buffered:
            continue
        need = False
        for g in ev[i + 1:]:
            if g[3] != e[3]:
                continue
            if g[1] == 'P' and g[2] == e[2]:
                continue          # the remaining attachment rows of the same pass
            if g[1] == 'R':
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
    print(f'frame {FA}: attachment stores {nst}, {tot / 1e6:.1f} MB; provably unneeded {nsave}, {save / 1e6:.1f} MB ({pct:.0f}%) for the reads in this dump only; attachment loads {load_b / 1e6:.1f} MB (not judged)')
    for k, v in rows.most_common(10):
        kind = 'depth' if k[0] in ('d', 's') else 'color'
        print(f'  {kind} fmt{k[1]} {k[2]}x{k[3]}: {v / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
