#!/usr/bin/env python3
# Adjacent passes with the same set of attachments (serial + mip level + layer range + render area) where the later one loads without clearing: if the split in between is not necessary, merging saves one full load and one full store of each loaded attachment
import collections, sys
from tbdr_common import att_bytes, parse_buffer_attachment, parse_p_line, parse_texture_read


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.exit('usage: tbdr_pass_merge.py <log containing PASSDUMP>')
    passes = collections.OrderedDict()
    order = []
    bindings = collections.defaultdict(set)
    after = collections.defaultdict(set)
    buffered = set()
    FA = None
    with open(args[0], errors='replace') as src:
        for line in src:
            p_row = parse_p_line(line)
            if p_row is not None:
                f, p, slot, s, fmt, _w, _h, lv, sl, act, samples, area = p_row
                if FA is None:
                    FA = f
                if f != FA:
                    break
                if p not in passes:
                    passes[p] = []
                    order.append(p)
                passes[p].append((slot, s, lv, sl, act, att_bytes(area, fmt, samples, slot), area))
                continue
            alias = parse_buffer_attachment(line)
            if alias is not None and alias[0] == FA:
                buffered.add(alias[1])
                continue
            read = parse_texture_read(line)
            if read is not None and read[0] == FA:
                _, p, ser = read
                if p is None:
                    after[order[-1]].add(ser)
                else:
                    bindings[p].add(ser)
    if FA is None:
        print('no [pass] P rows found')
        return
    key = lambda p: tuple(sorted((a[0], a[1], a[2], a[3], a[6]) for a in passes[p]))
    n = sv = 0
    ex = []
    for a, b in zip(order, order[1:]):
        # An attachment-less pass still takes a pass number.
        if b != a + 1 or a in buffered or b in buffered:
            continue
        if key(a) == key(b) and all(x[4] != 'clear' for x in passes[b]) and any(x[4] == 'load' for x in passes[b]):
            sers = {x[1] for x in passes[a]}
            if sers.isdisjoint(after[a]) and sers.isdisjoint(bindings[b]):
                bb = sum(x[5] for x in passes[b] if x[4] == 'load')
                n += 1
                sv += 2 * bb
                ex.append((a, b, bb))
    print(f'frame {FA}: {len(order)} passes with attachments; adjacent passes with matching attachments loaded by the second pass and no recorded intervening or shader read of them: {n}; merging saves {sv / 1e6:.1f} MB/frame (one load and one store)')
    for a, b, bb in ex[:12]:
        atts = ' '.join(f'{x[0]}:ser{x[1]}' for x in passes[b] if x[4] == 'load')
        print(f'  {a}→{b}: {atts}  {bb / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
