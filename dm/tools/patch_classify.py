#!/usr/bin/env python3
"""Automatic classification and consistency auditing for all nxnative patches.

Classifies every patch source uniformly along orthogonal axes:
- binding scope (`now`): host / sdk / engine / game / build (derived from source & table)
- update resilience (`locator`): runtime / structural / fingerprint + find / fingerprint / fixed
- FDE requirement (`fde_required`): whether .eh_frame unwind ranges are required
- mechanism & effects: inline cut / alias_only cut / fps_60 trampoline / observation gate /
  frame-step stub / in-place stub / trampoline stub / host table / shader rule / profile switch
- inferred purpose constraints: cross-checked against manual BINDING entries to catch drift

Usage:
  patch_classify.py [--binding SCOPE] [--locator LOC] [--mechanism MECH]
                    [--purpose PURPOSE] [--no-fde] [--audit] [--json]
"""
import argparse
import dis
import functools
import importlib.util
import inspect
import json
import pathlib
import re
import sys
import types

REPO = pathlib.Path(__file__).resolve().parents[2]
SDK = REPO / 'dm/tools/sdk_patches.py'
ENGINE = REPO / 'dm/tools/engine_patches.py'

# Binding scope from loosest to tightest (GitHub issue #635).
BINDINGS = {
    'host': ('Horizon / NVN / Vulkan semantics', 'nothing in the binary', 'every game and update'),
    'sdk': ('Nintendo SDK code (the `sdk` module)', 'a symbol, or a fingerprint of a reviewed SDK implementation', 'any game shipping that implementation'),
    'engine': ('middleware code: Unreal, Unity, Snowdrop, KTGL, sead, PhysX', 'a registered name, a string, or a fingerprint per engine version', 'any game on that engine version'),
    'game': ("the game's own code, or its profile's data", 'a structural locator (`calls`/`locate`), a function fingerprint (`MATCH_*`), or a profile key', "the game's updates that keep the matched structure or function"),
    'build': ('fixed offsets', 'the NSO build ID', 'nothing: redone for every update'),
}

# Update resilience (auto-derived from patch code).
LOCATORS = {
    'runtime': ('host semantics or a profile switch (no binary lookup)', 'every update'),
    'structural': ('an import anchor (`calls` + `find`), an image locator (`locate`), or an engine-discovery pass', 'code movement, callee changes and register reallocation while the verified structure holds'),
    'fingerprint + find': ('a whole-function SHA-256 fingerprint (for the anchor or inside a `locate`/`find` helper) plus structural checks', 'updates only while every fingerprinted function and its direct callees keep the same normalized code'),
    'fingerprint': ('a whole-function SHA-256 fingerprint (`size` + `fingerprints`, including direct callees)', 'updates only while every fingerprinted function and its direct callees keep the same normalized code'),
    'fixed': ('fixed module offsets keyed by NSO build ID (`CUTS`, `OBS`, `FRAME_STEP`, `STUBS`, or host rows)', 'nothing: redone for every update that rebuilds the module'),
}

LOCATOR_RANK = {k: i for i, k in enumerate(LOCATORS)}
RANK = {b: i for i, b in enumerate(BINDINGS)}
PURPOSES = ('address space', 'memory', 'race', 'frame rate', 'power', 'rendering', 'shaders', 'runtime')
UNREVIEWED = 'unreviewed'

OTHER_STEP = 0x200000
OTHER_BASE = 0x4000000   # Place matched dependencies 2 MiB apart, within branch reach of the primary function and the patch area.


def load_module(path, tag):
    """Load a Python patch file by path without polluting sys.modules."""
    spec = importlib.util.spec_from_file_location(f'patches_cls_{tag}', path)
    if spec is None or spec.loader is None:
        raise ImportError(f'cannot load {path}')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def binding_error(e, own=False):
    """Validate a BINDING entry schema, returning an error string or None."""
    if not isinstance(e, dict) or set(e) - {'what', 'now', 'goal', 'purpose', 'why', 'blocked', 'kept', 'checked'} or \
            not all(isinstance(e.get(k), str) and e[k] for k in ('what', 'now', 'goal', 'purpose', 'why')) or \
            not all(isinstance(e[k], str) and e[k] for k in ('blocked', 'kept', 'checked') if k in e):
        return f'not {{what, now, goal, purpose, why[, blocked or kept][, checked]}} strings: {e!r}'
    if e['goal'] == UNREVIEWED:
        if not own or e['now'] != 'build':
            return f'{e["what"]}: only a game\'s own build-bound patch may leave its goal unreviewed'
        if 'blocked' in e or 'kept' in e:
            return f'{e["what"]}: an unreviewed goal has no gap to block or keep'
    elif e['now'] not in RANK or e['goal'] not in RANK:
        return f'{e["what"]}: bindings are {", ".join(BINDINGS)}'
    elif RANK[e['goal']] > RANK[e['now']]:
        return f'{e["what"]}: the goal {e["goal"]} is tighter than the binding now, {e["now"]}'
    if e['purpose'] not in PURPOSES:
        return f'{e["what"]}: purposes are {", ".join(PURPOSES)}'
    if ('blocked' in e or 'kept' in e) and e['now'] == e['goal']:
        return f'{e["what"]}: blocked and kept are reasons a gap stays open; this patch is at its goal'
    if 'blocked' in e and 'kept' in e:
        return f'{e["what"]}: a gap is blocked or kept, not both'
    return None


def same(e):
    return (e['what'], e['now'], e['goal'], e['purpose'])


def status(e):
    if e['goal'] == UNREVIEWED:
        return UNREVIEWED
    if e['now'] == e['goal']:
        return 'at goal'
    if 'blocked' in e:
        return f'blocked: {e["blocked"]}'
    if 'kept' in e:
        return f'kept: {e["kept"]}'
    return 'gap'


def checked(e):
    return f'checked: {e["checked"]}' if 'checked' in e else 'judgement'


def reason(e):
    return e['why'][:1].upper() + e['why'][1:]


def arrow(e):
    if e['now'] == e['goal']:
        return f'`{e["now"]}`'
    if e['goal'] == UNREVIEWED:
        return f'`{e["now"]}` → {UNREVIEWED}'
    return f'`{e["now"]}` → `{e["goal"]}`'


def payoff(gap):
    """Sort key for Gaps: open gaps, then blocked, kept, unreviewed; most games first, then largest binding gap."""
    e, _, ids = gap
    group = 3 if e['goal'] == UNREVIEWED else 1 if 'blocked' in e else 2 if 'kept' in e else 0
    return group, -max(1, len(ids)), RANK.get(e['goal'], 0) - RANK[e['now']], e['what'].casefold()


_FP_METHODS = frozenset(('locate', 'locate_rule', 'fingerprint'))
_HEX64_RE = re.compile(r'^[0-9a-f]{64}$')


def _is_repo_file(filename):
    if not filename or filename.startswith('<'):
        return True
    try:
        pathlib.Path(filename).resolve().relative_to(REPO)
        return True
    except ValueError:
        return False


def _unwrap_fn(obj):
    extra_vals = []
    while isinstance(obj, functools.partial):
        extra_vals.extend(obj.args)
        if obj.keywords:
            extra_vals.extend(obj.keywords.values())
        obj = obj.func
    if inspect.ismethod(obj):
        obj = obj.__func__
    if inspect.isfunction(obj) and _is_repo_file(obj.__code__.co_filename):
        return obj, extra_vals
    return None, ()


def _iter_code_objects(code):
    yield code
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            yield from _iter_code_objects(c)


def _extract_fp_groups(val, seen=None):
    """Extract fingerprint groups (each a frozenset of 64-hex SHA-256 hashes for one function) from a Python value."""
    if isinstance(val, str):
        return [frozenset((val,))] if _HEX64_RE.match(val) else []
    if not isinstance(val, (tuple, list, set, frozenset, dict)):
        return []
    if seen is None:
        seen = set()
    vid = id(val)
    if vid in seen:
        return []
    seen.add(vid)
    if isinstance(val, dict):
        if 'fingerprints' in val and isinstance(val['fingerprints'], (list, tuple, set, frozenset)):
            fps = frozenset(x for x in val['fingerprints'] if isinstance(x, str) and _HEX64_RE.match(x))
            groups = [fps] if fps else []
            if isinstance(val.get('called_by'), dict):
                groups.extend(_extract_fp_groups(val['called_by'], seen))
            return groups
        groups = []
        for item in val.values():
            groups.extend(_extract_fp_groups(item, seen))
        return groups
    if val and all(isinstance(x, str) and _HEX64_RE.match(x) for x in val):
        return [frozenset(val)]
    groups = []
    for item in val:
        groups.extend(_extract_fp_groups(item, seen))
    return groups


def _code_fp_info(code):
    """Inspect one code object's bytecode for fingerprint method calls, attribute accesses, and literal fingerprint groups."""
    insns = list(dis.get_instructions(code))
    uses_fp = False
    attrs = set()
    consumed = set()
    groups = []

    for i, ins in enumerate(insns):
        if ins.opname in ('LOAD_ATTR', 'LOAD_METHOD'):
            attrs.add(ins.argval)
            if ins.argval in _FP_METHODS:
                uses_fp = True
        elif ins.opname in ('BUILD_LIST', 'BUILD_TUPLE', 'BUILD_SET') and isinstance(ins.arg, int) and ins.arg >= 2:
            start = i - ins.arg
            if start >= 0 and all(
                insns[k].opname == 'LOAD_CONST'
                and isinstance(insns[k].argval, str)
                and _HEX64_RE.match(insns[k].argval)
                for k in range(start, i)
            ):
                groups.append(frozenset(insns[k].argval for k in range(start, i)))
                consumed.update(range(start, i))

    for i, ins in enumerate(insns):
        if i in consumed or ins.opname != 'LOAD_CONST' or isinstance(ins.argval, types.CodeType):
            continue
        if i > 0 and insns[i - 1].opname in ('LOAD_ATTR', 'LOAD_METHOD') and insns[i - 1].argval == 'fromhex':
            continue
        groups.extend(_extract_fp_groups(ins.argval))

    return uses_fp, attrs, groups


def _merge_fp_groups(*group_lists):
    """Deduplicate fingerprint groups, dropping any group subsumed by a larger multi-variant group."""
    raw = []
    for gl in group_lists:
        for g in gl:
            if g:
                raw.append(g)
    out = []
    for g in sorted(raw, key=len, reverse=True):
        if not any(g <= existing for existing in out):
            out.append(g)
    return tuple(out)


def _rule_callbacks(rule):
    cbs = [rule[k] for k in ('locate', 'find', 'check') if k in rule]
    for f in rule.get('functions', ()):
        if 'check' in f:
            cbs.append(f['check'])
    return cbs


def _hidden_fp_info(rule):
    """Detect whole-function fingerprint calls hidden inside a rule's locate/find/check helpers.

    Returns (uses_fp, groups) where uses_fp is True iff any reachable repo helper invokes
    Image.locate / Image.locate_rule / Image.fingerprint, and groups lists the distinct
    per-function SHA-256 fingerprint sets referenced by those reachable helpers.
    """
    visited = set()
    queue = []
    referenced_vals = []

    def enqueue(obj):
        fn, extra = _unwrap_fn(obj)
        referenced_vals.extend(extra)
        if fn is not None and id(fn) not in visited:
            visited.add(id(fn))
            queue.append(fn)

    for cb in _rule_callbacks(rule):
        enqueue(cb)

    uses_fp = False
    code_groups = []

    while queue:
        fn = queue.pop(0)
        globs = fn.__globals__
        closure = {}
        if fn.__closure__ and fn.__code__.co_freevars:
            for name, cell in zip(fn.__code__.co_freevars, fn.__closure__):
                try:
                    closure[name] = cell.cell_contents
                except ValueError:
                    pass
        if fn.__defaults__:
            referenced_vals.extend(fn.__defaults__)
        if fn.__kwdefaults__:
            referenced_vals.extend(fn.__kwdefaults__.values())

        for code in _iter_code_objects(fn.__code__):
            c_fp, c_attrs, c_groups = _code_fp_info(code)
            if c_fp:
                uses_fp = True
            code_groups.extend(c_groups)
            for name in (*code.co_names, *code.co_freevars):
                val = closure.get(name, globs.get(name))
                if val is None:
                    continue
                if isinstance(val, types.ModuleType):
                    if _is_repo_file(getattr(val, '__file__', None)):
                        for attr in c_attrs:
                            target = getattr(val, attr, None)
                            if target is None:
                                continue
                            sub, extra = _unwrap_fn(target)
                            referenced_vals.extend(extra)
                            if sub is not None and id(sub) not in visited:
                                visited.add(id(sub))
                                queue.append(sub)
                            elif not callable(target):
                                referenced_vals.append(target)
                elif callable(val):
                    enqueue(val)
                else:
                    referenced_vals.append(val)

    if not uses_fp:
        return False, ()

    val_groups = []
    for val in referenced_vals:
        val_groups.extend(_extract_fp_groups(val))
    return True, _merge_fp_groups(code_groups, val_groups)


def _declared_fp_groups(rule):
    groups = []
    if 'functions' in rule:
        for f in rule['functions']:
            fps = frozenset(x for x in f.get('fingerprints', ()) if isinstance(x, str) and _HEX64_RE.match(x))
            if fps:
                groups.append(fps)
            if 'called_by' in f:
                cb_fps = frozenset(x for x in f['called_by'].get('fingerprints', ()) if isinstance(x, str) and _HEX64_RE.match(x))
                if cb_fps:
                    groups.append(cb_fps)
        return groups
    fps = frozenset(x for x in rule.get('fingerprints', ()) if isinstance(x, str) and _HEX64_RE.match(x))
    if fps:
        groups.append(fps)
    if 'called_by' in rule:
        cb_fps = frozenset(x for x in rule['called_by'].get('fingerprints', ()) if isinstance(x, str) and _HEX64_RE.match(x))
        if cb_fps:
            groups.append(cb_fps)
    others = rule.get('others', {})
    if isinstance(others, dict):
        for v in others.values():
            if isinstance(v, dict):
                o_fps = frozenset(x for x in v.get('fingerprints', ()) if isinstance(x, str) and _HEX64_RE.match(x))
                if o_fps:
                    groups.append(o_fps)
    return groups


def rule_locator(rule):
    """Derive update-resilience class from a MATCH_* rule dict."""
    uses_fp, _ = _hidden_fp_info(rule)
    if 'locate' in rule or 'calls' in rule:
        return 'fingerprint + find' if uses_fp else 'structural'
    if 'find' in rule:
        return 'fingerprint + find'
    return 'fingerprint'


def rule_fns(rule):
    """Count distinct functions matched or checked by a MATCH_* rule."""
    uses_fp, hidden_groups = _hidden_fp_info(rule)
    if 'locate' in rule or 'calls' in rule:
        if uses_fp:
            return max(1, len(hidden_groups))
        return 1 + int('called_by' in rule) + len(rule.get('others', ()))
    if 'functions' in rule:
        declared = sum(1 + int('called_by' in f) for f in rule['functions'])
    else:
        declared = 1 + int('called_by' in rule) + len(rule.get('others', ()))
    if not uses_fp:
        return declared
    merged = _merge_fp_groups(_declared_fp_groups(rule), hidden_groups)
    return max(declared, len(merged))


def rule_fp_variants(rule):
    """Count fingerprint variants carried by a MATCH_* rule."""
    if 'functions' in rule:
        vals = []
        for f in rule['functions']:
            vals.append(len(f.get('fingerprints', ())))
            if 'called_by' in f:
                vals.append(len(f['called_by'].get('fingerprints', ())))
    else:
        others = rule.get('others', {})
        vals = [len(rule.get('fingerprints', ()))]
        if 'called_by' in rule:
            vals.append(len(rule['called_by'].get('fingerprints', ())))
        if isinstance(others, dict):
            vals.extend(len(v.get('fingerprints', ())) for v in others.values() if isinstance(v, dict))
    uses_fp, hidden_groups = _hidden_fp_info(rule)
    if uses_fp:
        vals.extend(len(g) for g in hidden_groups)
    return max(vals, default=1)


def rule_fde_required(table, rule):
    """Whether a MATCH_* rule depends on .eh_frame unwind ranges (FDEs)."""
    if table in ('MATCH_STUBS', 'MATCH_FRAME_STEP') and 'locate' in rule and not _hidden_fp_info(rule)[0]:
        return False
    return True


def _run_stub_mock(fn, base, others, found):
    pos, emitted_words, puts = [0x6000000], [0], []

    def emit(w):
        pos[0] += 4
        emitted_words[0] += 1

    at = {label: OTHER_BASE + i * OTHER_STEP for i, label in enumerate(others)}
    ctx = types.SimpleNamespace(
        here=lambda: pos[0],
        use_area=lambda site: None,
        emit=emit,
        site=lambda off, orig: None,
        put=lambda off, words, why: puts.append((off, why)),
        state=0x9000000,
        scratch=0x9000100,
        fps_mode=0x9000000,
        render_scale=0,
        step_max=0,
        base=base,
        others=at,
        found=found,
        capabilities=set(),
        fps_ready=False,
        address=lambda off, lo_off=None: 0,
        unity_qs=(0, 0, 0, 4, 0),
        unity_target=0,
        ue_cvars={'t.MaxFPS': 0x1000},
    )
    fn(ctx)
    in_others = {label: sorted((off - a, why) for off, why in puts if a <= off < a + OTHER_STEP) for label, a in at.items()}
    sites = sorted((off, why) for off, why in puts if off < OTHER_BASE)
    return {
        'sites': sites,
        'other_sites': in_others,
        'emitted': emitted_words[0],
        'render_scale': ctx.render_scale,
        'step_max': ctx.step_max,
        'capabilities': sorted(ctx.capabilities),
    }


def stub_effects(fn, *, base=0, others=(), found=None):
    """Execute a stub callable against a deterministic mock context and extract sites, words emitted, and capabilities."""
    try:
        return _run_stub_mock(fn, base, others, found)
    except TypeError:
        # Some engine_patches rules store descriptive ('Game Ver', addr) tuples in reviewed rather than find() output.
        if isinstance(found, tuple) and found and isinstance(found[0], str):
            return _run_stub_mock(fn, base, others, 0)
        raise


def frame_step_sites(fn, base=0, others=(), found=None):
    """Legacy tuple view over stub_effects: (sites, render_scale, other_sites, capabilities)."""
    eff = stub_effects(fn, base=base, others=others, found=found)
    return eff['sites'], eff['render_scale'], eff['other_sites'], eff['capabilities']


def match_groups(mod):
    """[(table, module, name, locator, max_fns, fp_variants)] for every MATCH_* patch group in mod."""
    out = []
    for tbl in ('MATCH_CUTS', 'MATCH_FRAME_STEP', 'MATCH_STUBS'):
        for mname, rules in getattr(mod, tbl, {}).items():
            by_name = {}
            for r in rules:
                by_name.setdefault(r['name'], []).append(r)
            for name, rs in by_name.items():
                locs = sorted({rule_locator(r) for r in rs}, key=LOCATOR_RANK.__getitem__)
                loc = locs[-1]
                fns = max(rule_fns(r) for r in rs)
                variants = sum(max(1, rule_fp_variants(r)) for r in rs) if 'fingerprint' in loc else len(rs)
                out.append((tbl, mname, name, loc, fns, variants))
    return out


def _cut_sites_count(rule):
    if 'functions' in rule:
        return sum(len(f['cuts']) for f in rule['functions'])
    if 'cuts' in rule:
        return len(rule['cuts'])
    return None


def _stub_mechanism(table, rule, eff):
    if table == 'MATCH_FRAME_STEP':
        return 'frame-step stub'
    if eff is not None and eff['emitted'] == 0:
        return 'in-place stub'
    return 'trampoline stub'


def _cut_mechanism(rule):
    if rule.get('fps_60'):
        return 'fps_60 trampoline'
    if rule.get('alias_only'):
        return 'alias_only cut'
    return 'inline cut'


def _inferred_rule_purposes(table, rule, eff):
    out = set()
    if rule.get('alias_only'):
        out.add('address space')
    if rule.get('fps_60') or rule.get('fps_required'):
        out.add('frame rate')
    if eff is not None:
        if eff['step_max'] or 'FRAME_STEP_120' in eff['capabilities']:
            out.add('frame rate')
    if table == 'MATCH_FRAME_STEP' and not (
            eff and not eff['step_max']
            and eff['render_scale'] and not eff['capabilities']):
        # Pure render-scale stubs (e.g. Hades II) have purpose='rendering'; frame-ratio/step stubs are 'frame rate'.
        if eff and any('frame' in why.lower() or 'step' in why.lower() or 'interval' in why.lower() for _, why in eff['sites']):
            out.add('frame rate')
    return out


def classify_rule_group(table, module_name, rules, *, source_kind, engine_rule_names=()):
    """Derive complete classification metadata for a same-name group of MATCH_* alternative rules."""
    name = rules[0]['name']
    locs = sorted({rule_locator(r) for r in rules}, key=LOCATOR_RANK.__getitem__)
    loc = locs[-1]
    fde_required = any(rule_fde_required(table, r) for r in rules)
    fns = max(rule_fns(r) for r in rules)
    variants = sum(max(1, rule_fp_variants(r)) for r in rules) if 'fingerprint' in loc else len(rules)

    eff = None
    inferred_purposes = set()
    mechanisms = set()
    effects = set()
    site_counts = []

    if table == 'MATCH_CUTS':
        for r in rules:
            mechanisms.add(_cut_mechanism(r))
            inferred_purposes |= _inferred_rule_purposes(table, r, None)
            if r.get('alias_only'):
                effects.add('alias_only')
            if r.get('fps_60'):
                effects.add('fps_60')
            sc = _cut_sites_count(r)
            if sc is not None:
                site_counts.append(sc)
    else:
        for r in rules:
            reviewed = r.get('reviewed') or [None]
            eff_r = stub_effects(r['stub'], others=r.get('others', ()), found=reviewed[0])
            if eff is None:
                eff = eff_r
            mechanisms.add(_stub_mechanism(table, r, eff_r))
            inferred_purposes |= _inferred_rule_purposes(table, r, eff_r)
            if r.get('fps_required'):
                effects.add('fps_required')
            if eff_r['emitted'] == 0:
                effects.add('in_place')
            else:
                effects.add('trampoline')
            if eff_r['render_scale']:
                effects.add(f'render_scale={eff_r["render_scale"]}')
            if eff_r['step_max']:
                effects.add(f'step_max={eff_r["step_max"]}')
            for cap in eff_r['capabilities']:
                effects.add(f'cap:{cap}')
            sc = len(eff_r['sites']) + sum(len(v) for v in eff_r['other_sites'].values())
            site_counts.append(sc)

    effects.add('fde' if fde_required else 'no_fde')

    # Determine current binding scope (`now`).
    if source_kind == 'sdk':
        now = 'sdk'
    elif source_kind == 'engine':
        now = 'engine'
    elif name in engine_rule_names:
        # Opt-in rules imported from engine_patches can be shared across a game's variants ('game') or engine-scoped ('engine').
        now = 'game'
    else:
        now = 'game'

    return {
        'name': name,
        'table': table,
        'module': module_name,
        'now': now,
        'locator': loc,
        'fde_required': fde_required,
        'mechanism': ', '.join(sorted(mechanisms)),
        'fns': fns,
        'variants': variants,
        'sites': site_counts[0] if site_counts else None,
        'effects': sorted(effects),
        'inferred_purposes': sorted(inferred_purposes),
        'alternatives': len(rules),
    }


def classify_module_rules(mod, *, source_kind, engine_rule_names=()):
    """Classify every MATCH_* rule group in a loaded patch module."""
    out = []
    for tbl in ('MATCH_CUTS', 'MATCH_FRAME_STEP', 'MATCH_STUBS'):
        for mname, rules in getattr(mod, tbl, {}).items():
            by_name = {}
            for r in rules:
                by_name.setdefault(r['name'], []).append(r)
            for group in by_name.values():
                out.append(classify_rule_group(tbl, mname, group, source_kind=source_kind, engine_rule_names=engine_rule_names))
    return out


def classify_fixed_tables(mod):
    """Classify all build-ID keyed tables (CUTS, OBS, FRAME_STEP, STUBS) in a loaded patch module."""
    out = []
    alias_cuts = getattr(mod, 'ALIAS_CUTS', {})
    for bid, cuts in getattr(mod, 'CUTS', {}).items():
        alias_offs = set(alias_cuts.get(bid, ()))
        effects = ['no_fde']
        inferred = set()
        if alias_offs:
            effects.append('alias_only')
            inferred.add('address space')
        mech = 'alias_only cut' if alias_offs and len(alias_offs) == len(cuts) else 'inline cut'
        out.append({
            'name': f'CUTS[{bid[:8]}]',
            'table': 'CUTS',
            'build_id': bid,
            'now': 'build',
            'locator': 'fixed',
            'fde_required': False,
            'mechanism': mech,
            'sites': len(cuts),
            'effects': sorted(effects),
            'inferred_purposes': sorted(inferred),
        })
    for bid, gates in getattr(mod, 'OBS', {}).items():
        out.append({
            'name': f'OBS[{bid[:8]}]',
            'table': 'OBS',
            'build_id': bid,
            'now': 'build',
            'locator': 'fixed',
            'fde_required': False,
            'mechanism': 'observation gate',
            'sites': len(gates),
            'effects': ['no_fde'],
            'inferred_purposes': [],
        })
    for tbl, mech_name in (('FRAME_STEP', 'frame-step stub'), ('STUBS', 'stub')):
        for bid, fn in getattr(mod, tbl, {}).items():
            eff = stub_effects(fn)
            effects = {'no_fde', 'in_place' if eff['emitted'] == 0 else 'trampoline'}
            inferred = set()
            if eff['render_scale']:
                effects.add(f'render_scale={eff["render_scale"]}')
            if eff['step_max']:
                effects.add(f'step_max={eff["step_max"]}')
                inferred.add('frame rate')
            for cap in eff['capabilities']:
                effects.add(f'cap:{cap}')
                if cap == 'FRAME_STEP_120':
                    inferred.add('frame rate')
            mech = mech_name if tbl == 'FRAME_STEP' else ('in-place stub' if eff['emitted'] == 0 else 'trampoline stub')
            out.append({
                'name': f'{tbl}[{bid[:8]}]',
                'table': tbl,
                'build_id': bid,
                'now': 'build',
                'locator': 'fixed',
                'fde_required': False,
                'mechanism': mech,
                'sites': len(eff['sites']),
                'effects': sorted(effects),
                'inferred_purposes': sorted(inferred),
            })
    return out


def audit_module(mod, *, source_kind, label, engine_exported=()):
    """Verify that BINDING entries match the module's actual patch tables and flags. Returns a list of error strings."""
    errors = []
    own = source_kind == 'game'
    bindings = getattr(mod, 'BINDING', None)
    if source_kind != 'engine':
        if not bindings:
            return [f'{label}: missing BINDING']
        for e in bindings:
            err = binding_error(e, own=own)
            if err:
                errors.append(f'{label}: BINDING {err}')
    else:
        bindings = bindings or []

    rules = classify_module_rules(mod, source_kind=source_kind)
    fixed = classify_fixed_tables(mod)
    if errors:
        return errors

    if not own:
        return errors

    fixed_tables = {f['table'] for f in fixed}
    match_tables = {r['table'] for r in rules}
    now_values = {e['now'] for e in bindings}
    purposes = {e['purpose'] for e in bindings}

    # 1. now='build' must only appear when build-bound tables exist.
    if 'build' in now_values and not fixed_tables:
        errors.append(f'{label}: BINDING claims now=build, but no CUTS/OBS/FRAME_STEP/STUBS exist')
    # 2. now='game' must correspond to at least one MATCH_* rule.
    if 'game' in now_values and not match_tables:
        errors.append(f'{label}: BINDING claims now=game, but no MATCH_* rules exist')
    # 3. now='engine' in a game's patches.py must come from an engine_patches rule.
    if 'engine' in now_values:
        engine_names = {r['name'] for r in rules}
        if not (engine_names & set(engine_exported)):
            errors.append(f'{label}: BINDING claims now=engine, but no rule from engine_patches.py is present')
    # 4. Build-bound tables without any MATCH_* fallback must have a now='build' BINDING entry.
    if fixed_tables and not match_tables and 'build' not in now_values:
        errors.append(f'{label}: has build-bound tables ({", ".join(sorted(fixed_tables))}) without a now=build BINDING entry')
    # 5. Coexisting fixed + matched tables of the same kind mean a build remains build-bound.
    for fixed_tbl, match_tbl in (('CUTS', 'MATCH_CUTS'), ('FRAME_STEP', 'MATCH_FRAME_STEP'), ('STUBS', 'MATCH_STUBS')):
        if fixed_tbl in fixed_tables and match_tbl in match_tables and 'build' not in now_values:
            errors.append(f'{label}: has both {fixed_tbl} and {match_tbl} without a now=build BINDING entry')
    # 6. Structural purpose constraints must be reflected in BINDING.
    for item in (*rules, *fixed):
        for p in item['inferred_purposes']:
            if p not in purposes:
                errors.append(f'{label}: {item["name"]} implies purpose {p!r}, absent from BINDING ({sorted(purposes)})')

    return errors


def _engine_exported_names(eng):
    names = {r['name'] for tbl in ('MATCH_CUTS', 'MATCH_STUBS') for rs in getattr(eng, tbl, {}).values() for r in rs}
    for v in vars(eng).values():
        if isinstance(v, dict) and 'name' in v:
            names.add(v['name'])
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, dict) and 'name' in item:
                    names.add(item['name'])
    return names


def inventory(*, include_host_and_switches=True):
    """Build the unified patch inventory across all patches.py, sdk_patches.py, engine_patches.py, host, shaders, and switches."""
    sdk = load_module(SDK, 'sdk')
    eng = load_module(ENGINE, 'engine')
    eng_names = _engine_exported_names(eng)

    records = []
    # SDK-wide rules
    for r in classify_module_rules(sdk, source_kind='sdk'):
        records.append({**r, 'source': 'dm/tools/sdk_patches.py', 'game': None, 'goal': 'sdk', 'status': 'at goal'})
    for f in classify_fixed_tables(sdk):
        records.append({**f, 'source': 'dm/tools/sdk_patches.py', 'game': None, 'goal': 'sdk', 'status': 'gap'})

    # Engine-wide rules
    for r in classify_module_rules(eng, source_kind='engine'):
        records.append({**r, 'source': 'dm/tools/engine_patches.py', 'game': None, 'goal': 'engine', 'status': 'at goal'})

    # Per-game patch files
    for p in sorted((REPO / 'dm/games').glob('*/patches.py')):
        gid = p.parent.name
        mod = load_module(p, gid)
        rel_path = p.relative_to(REPO).as_posix()
        bindings = getattr(mod, 'BINDING', [])
        for r in classify_module_rules(mod, source_kind='game', engine_rule_names=eng_names):
            # If the profile explicitly classifies an engine_patches import as now='engine', preserve that binding.
            if r['name'] in eng_names and any(b['now'] == 'engine' and b['what'] == r['name'] for b in bindings):
                r['now'] = 'engine'
            records.append({**r, 'source': rel_path, 'game': gid})
        for f in classify_fixed_tables(mod):
            records.append({**f, 'source': rel_path, 'game': gid})

    if include_host_and_switches:
        import docs_patches
        gs = docs_patches.games()
        builds = docs_patches.build_rows(gs)
        for bid, rows in docs_patches.host_rows(builds).items():
            for p, line, what, entry in rows:
                records.append({
                    'name': f'{what} ({bid[:8]})',
                    'table': 'host_table',
                    'source': f'{docs_patches.rel(p)}:{line}',
                    'game': builds[bid][0][0].id if bid in builds else None,
                    'now': entry['now'],
                    'goal': entry['goal'],
                    'purpose': entry['purpose'],
                    'status': status(entry),
                    'locator': 'fixed',
                    'fde_required': False,
                    'mechanism': 'host build row',
                    'effects': ['no_fde'],
                })
        for p, line, comment, entry in docs_patches.shader_rules():
            records.append({
                'name': comment or f'{p.name}:{line}',
                'table': 'shader_rule',
                'source': f'{docs_patches.rel(p)}:{line}',
                'game': None,
                'now': entry['now'],
                'goal': entry['goal'],
                'purpose': entry['purpose'],
                'status': status(entry),
                'locator': 'fixed',
                'fde_required': False,
                'mechanism': 'shader lowering',
                'effects': ['no_fde'],
            })
        for k, v, gl in docs_patches.switches(gs):
            entry = docs_patches.classify(docs_patches.SWITCH_BINDING, k, v)
            if entry is None:
                raise SystemExit(f'profile key {k} {v}: a switch docs_patches.py SWITCH_BINDING does not classify')
            records.append({
                'name': f'{k} {v}',
                'table': 'profile_switch',
                'source': 'dm/games/*/game.tsv',
                'game': ','.join(g.id for g in gl),
                'now': entry['now'],
                'goal': entry['goal'],
                'purpose': entry['purpose'],
                'status': status(entry),
                'locator': 'runtime',
                'fde_required': False,
                'mechanism': 'profile switch',
                'effects': ['runtime'],
                'games_count': len(gl),
            })

    return records


def audit():
    """Run consistency checks across sdk_patches.py, engine_patches.py, and all dm/games/*/patches.py. Returns error list."""
    sdk = load_module(SDK, 'audit_sdk')
    eng = load_module(ENGINE, 'audit_engine')
    eng_names = _engine_exported_names(eng)

    errors = []
    errors.extend(audit_module(sdk, source_kind='sdk', label='dm/tools/sdk_patches.py'))
    errors.extend(audit_module(eng, source_kind='engine', label='dm/tools/engine_patches.py'))
    for p in sorted((REPO / 'dm/games').glob('*/patches.py')):
        gid = p.parent.name
        mod = load_module(p, f'audit_{gid}')
        errors.extend(audit_module(mod, source_kind='game', label=p.relative_to(REPO).as_posix(), engine_exported=eng_names))
    return errors


def main(argv=None):
    sys.path.insert(0, str(REPO / 'dm/tools'))
    sys.path.insert(0, str(REPO / 'dm/games'))
    ap = argparse.ArgumentParser(description='Classify and audit all patches across nxnative.')
    ap.add_argument('--binding', choices=tuple(BINDINGS), help='filter by derived binding scope (now)')
    ap.add_argument('--locator', choices=tuple(LOCATORS), help='filter by derived locator')
    ap.add_argument('--mechanism', help='filter by substring in mechanism')
    ap.add_argument('--purpose', choices=PURPOSES, help='filter by purpose (where classified)')
    ap.add_argument('--no-fde', action='store_true', help='show only rules/entries that do not require .eh_frame FDEs')
    ap.add_argument('--patches-only', action='store_true', help='exclude host rows, shader rules, and profile switches')
    ap.add_argument('--audit', action='store_true', help='run consistency checks and exit non-zero on any mismatch')
    ap.add_argument('--json', action='store_true', help='output matching records as JSON')
    args = ap.parse_args(argv)

    errors = audit()
    if args.audit:
        if errors:
            for err in errors:
                print(f'[RED] {err}', file=sys.stderr)
            return 1
        print('patch_classify: all patch files pass classification invariants')
        return 0

    recs = inventory(include_host_and_switches=not args.patches_only)
    if args.binding:
        recs = [r for r in recs if r['now'] == args.binding]
    if args.locator:
        recs = [r for r in recs if r['locator'] == args.locator]
    if args.mechanism:
        needle = args.mechanism.lower()
        recs = [r for r in recs if needle in r['mechanism'].lower()]
    if args.purpose:
        recs = [r for r in recs if r.get('purpose') == args.purpose or args.purpose in r.get('inferred_purposes', ())]
    if args.no_fde:
        recs = [r for r in recs if not r['fde_required']]

    if args.json:
        print(json.dumps({'records': recs, 'audit_errors': errors}, indent=2))
        return 1 if errors else 0

    for r in recs:
        fde = 'no-FDE' if not r['fde_required'] else 'FDE'
        extra = ''
        if r.get('fns'):
            extra += f' fns={r["fns"]}'
        if r.get('variants'):
            extra += f' vars={r["variants"]}'
        if r.get('sites') is not None:
            extra += f' sites={r["sites"]}'
        print(f'[{r["now"]:6s} | {r["locator"]:18s} | {fde:6s} | {r["mechanism"]:20s}] {r["source"]} :: {r["name"]}{extra}')
    print(f'\nTotal: {len(recs)} classified patch unit(s); audit errors: {len(errors)}')
    if errors:
        for err in errors:
            print(f'[RED] {err}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
