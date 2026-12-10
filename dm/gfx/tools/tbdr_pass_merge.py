#!/usr/bin/env python3
# Adjacent passes with the same set of attachments (serial + mip level + layer) where the later one loads all of them: if the split in between is not necessary, merging saves one full load and one full store
import collections, sys
from tbdr_common import att_bytes, parse_p_line, parse_r_line


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.exit('usage: tbdr_pass_merge.py <log containing PASSDUMP>')
    passes = collections.OrderedDict()
    order = []
    between = collections.defaultdict(set)
    FA = None
    with open(args[0], errors='replace') as src:
        for line in src:
            p_row = parse_p_line(line)
            if p_row is not None:
                f, p, slot, s, fmt, w, h, lv, sl, act = p_row
                if act == 'dontcare':
                    continue
                if FA is None:
                    FA = f
                if f != FA:
                    break
                if p not in passes:
                    passes[p] = []
                    order.append(p)
                passes[p].append((slot, s, lv, sl, act, att_bytes(w, h, lv, fmt, slot)))
                continue
            r_row = parse_r_line(line)
            if r_row is not None and FA is not None and r_row[0] == FA:
                between[r_row[1]].add(r_row[2])   # textures sampled in this pass
    if FA is None:
        print('no [pass] P rows found')
        return
    key = lambda p: tuple(sorted((a[0], a[1], a[2], a[3]) for a in passes[p]))
    n = sv = 0
    ex = []
    for a, b in zip(order, order[1:]):
        if key(a) == key(b) and all(x[4] == 'load' for x in passes[b]):
            sers = {x[1] for x in passes[a]}
            if not (sers & between[b]):   # the later pass samples its own attachment as a texture: cannot merge
                bb = sum(x[5] for x in passes[b])
                n += 1
                sv += 2 * bb
                ex.append((a, b, bb))
    print(f'frame {FA}: {len(order)} passes; splits between adjacent passes with the same attachments where the later pass loads them all and does not sample them: {n}; merging saves {sv / 1e6:.1f} MB/frame (one load and one store)')
    for a, b, bb in ex[:12]:
        atts = ' '.join(f'{x[0]}:ser{x[1]}' for x in passes[b])
        print(f'  {a}→{b}: {atts}  {bb / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
