#!/usr/bin/env python3
"""Translate NVN1 and NVN2 shader stages on demand for the Mac host.

Accepts raw control and code bytes captured from nvnProgramSetShaders across all
graphics and compute stages (vs, ps, cs, gs, hs, ds, ts, ms), using the exact
same translation and Metal compilation chain as dmsh_build.py, into an isolated
per-game persistent cache so packaged shader tables and libraries stay read-only.

Modes:
  dmsh_live.py <profile> <cache> <chain> <request> <key>
      Single-shader CLI (backwards-compatible with existing tests and tools).
  dmsh_live.py --daemon <profile> <cache> <chain>
      Persistent JSON-lines micro-batch worker reading requests on stdin and
      emitting one JSON result line per batch on stdout.
  dmsh_live.py --warm-pkg <profile> <cache> <chain> <pkg_dir> <keys_file>
      Batch-warm missing shader keys from an extracted shader/pkg directory into
      the live shader cache.
"""
import json
import mmap
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import cb_extent
except ImportError:
    cb_extent = None
import dmsh_chain

SUPPORTED_STAGES = ('vs', 'ps', 'cs', 'gs', 'hs', 'ds', 'ts', 'ms')


def _resolve_profile(profile_arg):
    """Load the game profile, falling back to DM_NVN_LIVE_PROFILE or repo dm/games/<id>
    when the packed app's Resources/dm folder omits game.tsv or shader_facts.tsv."""
    repo_games = Path(__file__).resolve().parents[2] / 'games'
    p = Path(profile_arg).resolve()
    candidates = [p]
    env_p = os.environ.get('DM_NVN_LIVE_PROFILE')
    if env_p:
        candidates.append(Path(env_p).resolve())
    for c in candidates:
        if (c / 'game.tsv').is_file():
            os.environ['DM_GAME'] = str(c)
            return dmsh_chain.load_game(), c
    # Infer title ID from DM_TITLE_ID or parent path if needed
    tid = os.environ.get('DM_TITLE_ID', '').strip().upper()
    if tid and (repo_games / tid / 'game.tsv').is_file():
        os.environ['DM_GAME'] = str(repo_games / tid)
        return dmsh_chain.load_game(), repo_games / tid
    os.environ['DM_GAME'] = str(p)
    return dmsh_chain.load_game(), p


def _source_only():
    v = os.environ.get('DM_NVN_RUNTIME_SOURCE')
    if v is not None and v != '':
        return v == '1'
    return False


def _cache_base(profile, cache, chain, source_only):
    base = Path(cache) / ('source' if source_only else 'library') / chain / dmsh_chain.inputs(profile)
    base.mkdir(parents=True, exist_ok=True)
    return base


def _copy_profile_tables(profile, profile_dir, extra_dirs=(), extra_cs_facts=None):
    shutil.copyfile(profile.table('game.tsv'), profile_dir / 'game.tsv')
    for name in ('shader_facts.tsv', 'bf_want.tsv', 'geo_pairs.tsv', 'mesh_pairs.tsv'):
        src = profile.table(name)
        if not src.is_file():
            for d in extra_dirs:
                cand = Path(d) / name
                if cand.is_file():
                    src = cand
                    break
        if src.is_file():
            shutil.copyfile(src, profile_dir / name)
    facts_dst = profile_dir / 'shader_facts.tsv'
    if not facts_dst.is_file():
        facts_dst.write_text('# live runtime facts\n')
    if extra_cs_facts:
        existing = set()
        for ln in facts_dst.read_text().splitlines():
            if ln and not ln.startswith('#'):
                existing.add(ln.split('\t', 1)[0])
        add_lines = []
        for k, fact in extra_cs_facts.items():
            if k not in existing:
                add_lines.append(f'{k}\t{json.dumps(fact, separators=(",", ":"))}\n')
        if add_lines:
            with open(facts_dst, 'a') as f:
                f.writelines(add_lines)


def _extract_cs_fact(control):
    import shader_binary as sb
    if sb.nvn2_ctl(control):
        if len(control) < 0x68:
            return None
        x, y, z = struct.unpack_from('<3I', control, 0x58)
        sh = struct.unpack_from('<I', control, 0x64)[0]
    else:
        if len(control) < 0x758:
            return None
        x, y, z = struct.unpack_from('<3I', control, 0x748)
        sh = struct.unpack_from('<I', control, 0x754)[0]
    if not (x and y and z):
        return None
    return {'local': [x, y, z], 'shared': (sh + 15) // 16 * 16}


def _cached_entry(cache_base, key, product_suffix):
    result = cache_base / key
    reflection = result / f'{key}_b.json'
    product = result / f'{key}_b{product_suffix}'
    if not (reflection.is_file() and product.is_file()):
        return None
    meta = result / 'meta.json'
    if meta.is_file():
        try:
            st = json.loads(meta.read_text()).get('stage')
            if st:
                return st, result
        except (OSError, ValueError):
            pass
    try:
        j = json.loads(reflection.read_text())
        st_short = j.get('stage', '')
        import shader_split as split
        st = split.STAGE_NAME.get(st_short, st_short)
        if st:
            return st, result
    except (OSError, ValueError):
        pass
    return None


def compile_batch(profile, cache, chain, items, pairs=(), extra_profile_dirs=(), allow_fallback_source=True):
    """Translate and compile a batch of shaders from raw (key, control_bytes, code_bytes).

    items: list of dicts {'key': str, 'control': bytes, 'code': bytes, 'want': bool (default True)}
    pairs: iterable of (vs_or_ms_key, ps_key) pairs for vs_pad / meshstage partner outputs
    Returns (results_dict, errors_dict) keyed by 16-hex shader key.
    """
    import shader_split as split
    import shader_lib

    current = dmsh_chain.version()
    if chain != current:
        raise ValueError(f'Mac host expects shader chain {chain}, compiler is {current}')

    source_only = _source_only()
    product_suffix = '.runtime.metal' if source_only else '.metallib'
    cache_base = _cache_base(profile, cache, chain, source_only)

    results = {}
    errors = {}
    validated = {}
    want_keys = []

    for it in items:
        key = it['key']
        want = it.get('want', True)
        if want:
            hit = _cached_entry(cache_base, key, product_suffix)
            if hit:
                results[key] = {'stage': hit[0], 'directory': str(hit[1])}
                continue
        control = it['control']
        code = it['code']
        stage = split.glslc_stage(control, code)
        if stage not in SUPPORTED_STAGES:
            if want:
                errors[key] = f'unsupported shader stage {stage!r}'
            continue
        if reason := split.check(key, stage, control, code):
            if want:
                errors[key] = reason
            continue
        if split.skey(control, code) != key:
            if want:
                errors[key] = 'shader bytes differ from the NVN program key'
            continue
        validated[key] = (stage, control, code)
        if want and key not in want_keys:
            want_keys.append(key)

    if not want_keys:
        return results, errors

    # Include any partner ps keys that were provided in items (even with want=False)
    # so dmsh_build.py's vs_pad / meshstage can inspect partner fragment inputs.
    active_pairs = [(a, b) for a, b in pairs if a in validated and b in validated]

    with TemporaryDirectory(prefix='batch-', dir=cache_base) as temporary:
        work = Path(temporary)
        profile_dir = work / profile.id
        profile_dir.mkdir()
        extra_cs_facts = {}
        for key, (stage, control, _code) in validated.items():
            if stage == 'cs':
                fact = _extract_cs_fact(control)
                if fact:
                    extra_cs_facts[key] = fact
        _copy_profile_tables(profile, profile_dir, extra_dirs=extra_profile_dirs, extra_cs_facts=extra_cs_facts)

        by_stage = {}
        for key, (stage, control, code) in validated.items():
            by_stage.setdefault(stage, []).append((key, control, code))

        map_rows = []
        for stage, entries in by_stage.items():
            fname = f'{stage}_live.bin'
            buf = bytearray()
            for key, control, code in entries:
                off = len(buf)
                header = struct.pack('<8s8s24xII8x', b'BTCDBTCD', bytes.fromhex(key), len(control), len(code))
                buf += header + code + control
                map_rows.append(f'{fname}\t{off}\t{split.STAGE_NAME[stage]}\t{key}\t/live\n')
            (work / fname).write_bytes(buf)

        (profile_dir / 'shader_map.tsv').write_text(''.join(map_rows))
        pair_lines = ['vs\tps\n'] + [f'{a}\t{b}\n' for a, b in active_pairs]
        (profile_dir / 'shader_pairs.tsv').write_text(''.join(pair_lines))

        jobs = str(min(max(len(want_keys), 1), 8))
        env = dict(
            os.environ,
            DM_GAME=str(profile_dir),
            DMSH_TARGETS='mac',
            J=jobs,
            DMSH_PROCS='0',
            DMSH_SOURCE_ONLY='1' if source_only else '0',
            DMSH_CAS=str(cache_base / '_cas'),
            # Building + probing a Metal PCH costs ~2s per subprocess; skip it for small live batches
            DMSH_PCH='0' if len(want_keys) <= 12 else '1',
        )
        for option in ('IOSOUT', 'DMSH_PREFILL', 'DMSH_PROGRESS'):
            env.pop(option, None)

        compiler = Path(__file__).with_name('dmsh_build.py')
        cmd = [sys.executable, '-B', str(compiler), str(work), str(work / 'libraries'), *want_keys]
        run = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=max(120, 20 * len(want_keys)))

        # If metal compiler lock fails on another machine, optionally fall back to runtime source mode
        if run.returncode and not source_only and allow_fallback_source and 'lock file' in (run.stderr + run.stdout):
            os.environ['DM_NVN_RUNTIME_SOURCE'] = '1'
            return compile_batch(profile, cache, chain, items, pairs=pairs,
                                 extra_profile_dirs=extra_profile_dirs, allow_fallback_source=False)

        lib_dir = work / 'libraries' / f'b-{chain}'
        library = shader_lib.view(lib_dir) if shader_lib.exists(lib_dir) else None
        rep_by_key = {}
        if library and (library / '_b_build.json').is_file():
            for row in json.loads((library / '_b_build.json').read_text()):
                rep_by_key[row['key']] = row

        for key in want_keys:
            stage = validated[key][0]
            stage_name = split.STAGE_NAME[stage]
            row = rep_by_key.get(key)
            if not library or not row or row.get('st') != 'ok':
                reason = (row.get('err') if row else '') or (run.stderr or run.stdout).strip()[-600:]
                errors[key] = reason or 'translation failed'
                continue

            dest = cache_base / key
            reflection = f'{key}_b.json'
            product = f'{key}_b{product_suffix}'
            ready = work / f'ready-{key}'
            ready.mkdir()
            for artifact in library.glob(key + '_*'):
                if artifact.name.endswith(('.json', product_suffix)):
                    (ready / artifact.name).write_bytes(artifact.read_bytes())
            # Slice-writing geometry shaders have only _b.json (gs_slice) and no metallib
            has_refl = (ready / reflection).is_file()
            is_gs_slice = False
            if has_refl:
                try:
                    refl_bytes = (ready / reflection).read_bytes()
                    refl_obj = json.loads(refl_bytes)
                    if stage == 'gs':
                        is_gs_slice = isinstance(refl_obj.get('gs_slice'), dict)
                    metal_path = library / f'{key}_b.metal'
                    if cb_extent and metal_path.is_file():
                        ext = cb_extent.tokens(refl_bytes, metal_path.read_bytes())
                        if ext:
                            refl_obj['cb_ext'] = ext
                            (ready / reflection).write_text(json.dumps(refl_obj))
                except (OSError, ValueError):
                    pass
            if not has_refl or (not is_gs_slice and not (ready / product).is_file()):
                errors[key] = 'translation did not produce a library and reflection'
                continue
            (ready / 'meta.json').write_text(json.dumps({'stage': stage_name}))
            try:
                ready.rename(dest)
            except OSError:
                if not (dest / reflection).is_file():
                    errors[key] = 'failed to publish live shader cache entry'
                    continue
            results[key] = {'stage': stage_name, 'directory': str(dest)}

    return results, errors


def compile_stage(profile, cache, chain, request, key):
    """Single-shader entry point (preserves original dmsh_live.py API)."""
    req = Path(request)
    control = (req / 'control').read_bytes()
    code = (req / 'code').read_bytes()
    results, errors = compile_batch(
        profile, cache, chain,
        [{'key': key, 'control': control, 'code': code, 'want': True}],
    )
    if key not in results:
        raise ValueError(errors.get(key, 'translation failed'))
    return results[key]['stage'], Path(results[key]['directory'])


def run_daemon(profile_arg, cache_arg, chain):
    """Persistent JSON-lines worker: reads batch requests on stdin, replies on stdout."""
    profile, profile_dir = _resolve_profile(profile_arg)
    cache = Path(cache_arg)
    extra_dirs = [profile_dir]
    if Path(profile_arg).resolve() != profile_dir:
        extra_dirs.append(Path(profile_arg).resolve())

    # Validate chain up front so bad configuration fails loudly once
    current = dmsh_chain.version()
    if chain != current:
        sys.exit(f'[RED] Mac host expects shader chain {chain}, compiler is {current}')

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            if msg.get('quit'):
                break
            req_dir = Path(msg['dir'])
            items = []
            for it in msg.get('items', []):
                k = it['key']
                ctl = (req_dir / f'{k}.ctl').read_bytes()
                code = (req_dir / f'{k}.code').read_bytes()
                items.append({'key': k, 'control': ctl, 'code': code, 'want': it.get('want', True)})
            pairs = [tuple(p) for p in msg.get('pairs', []) if len(p) == 2]
            results, errors = compile_batch(profile, cache, chain, items, pairs=pairs, extra_profile_dirs=extra_dirs)
            resp = {'ok': results, 'err': errors}
        except Exception as exc:
            resp = {'ok': {}, 'err': {'_batch': str(exc)}}
        sys.stdout.write(json.dumps(resp) + '\n')
        sys.stdout.flush()


def warm_from_pkg(profile_arg, cache_arg, chain, pkg_dir, keys_file):
    """Pre-warm a list of missing shader keys directly from an extracted shader/pkg folder."""
    profile, profile_dir = _resolve_profile(profile_arg)
    cache = Path(cache_arg)
    pkg = Path(pkg_dir)
    raw_keys = Path(keys_file).read_text().splitlines()
    want = []
    seen = set()
    for ln in raw_keys:
        k = ln.strip().split()[0][:16] if ln.strip() else ''
        if len(k) == 16 and all(c in '0123456789abcdefABCDEF' for c in k):
            k = k.lower()
            if k not in seen:
                seen.add(k)
                want.append(k)
    if not want:
        print('warm_pkg: 0 keys')
        return

    # Load shader_pairs.tsv to pull in paired fragment shaders for vs_pad / meshstage
    pairs = []
    needed_ps = set()
    pairs_path = profile.table('shader_pairs.tsv')
    if pairs_path.is_file():
        want_set = set(want)
        for ln in pairs_path.read_text().splitlines()[1:]:
            parts = ln.split('\t')
            if len(parts) >= 2 and parts[0] in want_set:
                pairs.append((parts[0], parts[1]))
                needed_ps.add(parts[1])

    find_keys = set(want) | needed_ps
    found = {}
    for fn in sorted(pkg.iterdir()):
        if not fn.name.endswith('.bin'):
            continue
        sz = fn.stat().st_size
        if not sz:
            continue
        with open(fn, 'rb') as f, mmap.mmap(f.fileno(), sz, access=mmap.ACCESS_READ) as m:
            offs = [x.start() for x in re.finditer(b'BTCDBTCD', m)] + [sz]
            for o, e in zip(offs, offs[1:]):
                k = m[o + 8:o + 16].hex()
                if k in find_keys and k not in found:
                    nctl, ncode = struct.unpack_from('<II', m, o + 0x28)
                    code = bytes(m[o + 0x38:o + 0x38 + ncode])
                    ctl = bytes(m[o + 0x38 + ncode:o + 0x38 + ncode + nctl])
                    found[k] = (ctl, code)

    want_found = [k for k in want if k in found]
    print(f'warm_pkg: {len(want_found)}/{len(want)} requested keys found in {pkg} (+{len(needed_ps & found.keys())} partner PS)')
    ok_n = err_n = 0
    chunk = 64
    for i in range(0, len(want_found), chunk):
        sub = want_found[i:i + chunk]
        sub_set = set(sub)
        sub_pairs = [(a, b) for a, b in pairs if a in sub_set and b in found]
        partner_only = {b for _, b in sub_pairs if b not in sub_set}
        items = [{'key': k, 'control': found[k][0], 'code': found[k][1], 'want': True} for k in sub]
        items += [{'key': k, 'control': found[k][0], 'code': found[k][1], 'want': False} for k in sorted(partner_only)]
        res, errs = compile_batch(profile, cache, chain, items, pairs=sub_pairs, extra_profile_dirs=[profile_dir])
        ok_n += len(res)
        err_n += len(errs)
        print(f'  chunk {i // chunk + 1}: +{len(res)} ok, {len(errs)} err (total {ok_n}/{len(want_found)})', flush=True)
        for ek, em in list(errs.items())[:3]:
            print(f'    err {ek}: {em[:160]}', flush=True)
    print(f'warm_pkg done: {ok_n} ready, {err_n} failed')


def main():
    args = sys.argv[1:]
    if len(args) == 4 and args[0] == '--daemon':
        run_daemon(args[1], args[2], args[3])
        return
    if len(args) == 6 and args[0] == '--warm-pkg':
        warm_from_pkg(args[1], args[2], args[3], args[4], args[5])
        return
    if len(args) != 5:
        sys.exit('usage: dmsh_live.py <profile> <cache> <chain> <request> <key> | --daemon <profile> <cache> <chain>')
    profile_arg, cache, chain, request, key = args
    try:
        profile, _ = _resolve_profile(profile_arg)
        stage, directory = compile_stage(profile, Path(cache), chain, Path(request), key)
        (Path(request) / 'result.json').write_text(json.dumps({'stage': stage, 'directory': str(directory)}))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'[RED] NVN runtime translation of {key}: {error}')


if __name__ == '__main__':
    main()
