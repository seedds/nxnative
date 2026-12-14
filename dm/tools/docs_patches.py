#!/usr/bin/env python3
# Writes docs/agents/game-patches.md, the index of game-specific code: per game, the rewriter's patches of its builds (CUTS, OBS, FRAME_STEP and STUBS sites, MATCH_CUTS and CAPABILITIES of its
# dm/games/<id>/patches.py, with each patch's reason), the host's rows keyed by its build IDs (32-hex string literals in dm/host and dm/gfx), and each patch's binding (below); then the SDK
# cuts of dm/tools/sdk_patches.py by sdk build and the games that ship it, the SDK-wide function-matched rules, translator rules keyed by a shader's code hash, and the profile keys that switch
# host behaviour away from their default, with the games that set them. The gaps (patches bound tighter than they could be) are listed first: the work list. Frame-step sites are found by running each
# FRAME_STEP function against a recording context (no game files). Run it after changing a patch file, a build-keyed host table or a profile key; --check only reports whether the page is
# current (dm/tools/tests/test_docs.py runs it).
# Usage: docs_patches.py [--check]
import importlib.util, inspect, re, subprocess, sys, pathlib, types

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'dm/tools')); sys.path.insert(0, str(REPO / 'dm/games'))
import game   # noqa: E402

OUT = REPO / 'docs' / 'agents' / 'game-patches.md'
SDK = REPO / 'dm/tools/sdk_patches.py'
ENGINE = REPO / 'dm/tools/engine_patches.py'
HOST = ['dm/host', 'dm/gfx', 'dm/ios']   # tracked files only: dm/host/gen and other build output are git-ignored
HOST_EXT = ('.c', '.m', '.mm', '.h', '.inc', '.swift')
# What a build-keyed host table does (the table's name in the source; a row of another table is listed under its own name)
TABLES = {'k_locks': 'engine frame limit set to fps_target', 'k_ue': "Unreal's allocator on a host malloc zone", 'k_nier_dr': 'frame interval and dynamic-resolution floor'}
# Profile keys that are not behaviour switches: per-game data or controls, not something the host does differently
NOT_SWITCHES = {'pad_layout', 'depth_mode', 'mem_used', 'sys_resource', 'shader_versions', 'shader_covers'}

# ---- Binding: what a patch's correctness is anchored to, from the loosest (GitHub issue #635). A patch is at its goal when its binding is the loosest it could have; the gap between the two
# is the work list. A patch file's BINDING is a list of {'what', 'now', 'goal', 'purpose', 'why'} with an optional 'blocked' (why the gap cannot close yet) or 'kept' (why it stays
# open on purpose: a decision, not an oversight), and an optional 'checked' (what was checked on game files, and when; without it the goal is a judgement); the host's build-keyed rows,
# translator rules and profile switches have their entries below, since they have no patch file. Every one must be classified: the page is not written otherwise. A bring-up need not guess
# the goal: a game's own build-bound patch may say goal 'unreviewed' (listed under Gaps, after the reviewed ones); nothing shared (sdk_patches.py, host rows, translator rules, switches) may
BINDINGS = {   # binding (scope): (anchored to, found by, survives)
    'host': ('Horizon / NVN / Vulkan semantics', 'nothing in the binary', 'every game and update'),
    'sdk': ('Nintendo SDK code (the `sdk` module)', 'a symbol, or a fingerprint of a reviewed SDK implementation', 'any game shipping that implementation'),
    'engine': ('middleware code: Unreal, Unity, Snowdrop, KTGL, sead, PhysX', 'a registered name, a string, or a fingerprint per engine version', 'any game on that engine version'),
    'game': ("the game's own code, or its profile's data", 'a structural locator (`calls`/`locate`), a function fingerprint (`MATCH_*`), or a profile key', "the game's updates that keep the matched structure or function"),
    'build': ('fixed offsets', 'the NSO build ID', 'nothing: redone for every update'),
}
LOCATORS = {   # update resilience (derived automatically from each patch's code, not BINDING): (how it finds its target, survives)
    'runtime': ('host semantics or a profile switch (no binary lookup)', 'every update'),
    'structural': ('an import anchor (`calls` + `find`), an image locator (`locate`), or an engine-discovery pass', 'code movement, callee changes and register reallocation while the verified structure holds'),
    'fingerprint + find': ('a whole-function SHA-256 fingerprint for the anchor plus a structural `find` check', 'updates only while the anchor function and its direct callees keep the same normalized code'),
    'fingerprint': ('a whole-function SHA-256 fingerprint (`size` + `fingerprints`, including direct callees)', 'updates only while every fingerprinted function and its direct callees keep the same normalized code'),
    'fixed': ('fixed module offsets keyed by NSO build ID (`CUTS`, `OBS`, `FRAME_STEP`, `STUBS`, host rows, or `tex_copy_staging`)', 'nothing: redone for every update that rebuilds the module'),
}
LOCATOR_RANK = {k: i for i, k in enumerate(LOCATORS)}
RANK = {b: i for i, b in enumerate(BINDINGS)}
PURPOSES = ('address space', 'memory', 'race', 'frame rate', 'power', 'rendering', 'shaders', 'runtime')
UNREVIEWED = 'unreviewed'   # a goal nobody has judged yet


def binding_error(e, own=False):   # what is wrong with a BINDING entry (own: in a game's own patches.py), or None
    if not isinstance(e, dict) or set(e) - {'what', 'now', 'goal', 'purpose', 'why', 'blocked', 'kept', 'checked'} or \
            not all(isinstance(e.get(k), str) and e[k] for k in ('what', 'now', 'goal', 'purpose', 'why')) or not all(isinstance(e[k], str) and e[k] for k in ('blocked', 'kept', 'checked') if k in e):
        return f'not {{what, now, goal, purpose, why[, blocked or kept][, checked]}} strings: {e!r}'
    if e['goal'] == UNREVIEWED:
        if not own or e['now'] != 'build': return f'{e["what"]}: only a game\'s own build-bound patch may leave its goal unreviewed'
        if 'blocked' in e or 'kept' in e: return f'{e["what"]}: an unreviewed goal has no gap to block or keep'
    elif e['now'] not in RANK or e['goal'] not in RANK: return f'{e["what"]}: bindings are {", ".join(BINDINGS)}'
    elif RANK[e['goal']] > RANK[e['now']]: return f'{e["what"]}: the goal {e["goal"]} is tighter than the binding now, {e["now"]}'
    if e['purpose'] not in PURPOSES: return f'{e["what"]}: purposes are {", ".join(PURPOSES)}'
    if ('blocked' in e or 'kept' in e) and e['now'] == e['goal']: return f'{e["what"]}: blocked and kept are reasons a gap stays open; this patch is at its goal'
    if 'blocked' in e and 'kept' in e: return f'{e["what"]}: a gap is blocked or kept, not both'
    return None


def same(e): return (e['what'], e['now'], e['goal'], e['purpose'])   # one patch, wherever it is listed (several games, or a cut and its host row)
def status(e):
    if e['goal'] == UNREVIEWED: return UNREVIEWED
    return 'at goal' if e['now'] == e['goal'] else f'blocked: {e["blocked"]}' if 'blocked' in e else f'kept: {e["kept"]}' if 'kept' in e else 'gap'
def checked(e): return f'checked: {e["checked"]}' if 'checked' in e else 'judgement'
def reason(e): return e["why"][:1].upper() + e["why"][1:]
def arrow(e): return f'`{e["now"]}`' if e['now'] == e['goal'] else f'`{e["now"]}` → {UNREVIEWED}' if e['goal'] == UNREVIEWED else f'`{e["now"]}` → `{e["goal"]}`'
def payoff(gap):   # the Gaps order: open gaps, then blocked, kept and unreviewed ones; in each, the most games reached first, then the farthest from the goal
    e, _, ids = gap
    group = 3 if e['goal'] == UNREVIEWED else 1 if 'blocked' in e else 2 if 'kept' in e else 0
    return group, -max(1, len(ids)), RANK.get(e['goal'], 0) - RANK[e['now']], e['what'].casefold()


# The host's build-keyed rows: (table, the start of the row's label ('' = any), main build ('' = any), entry); the first that fits classifies a row
HOST_BINDING = [
    ('k_locks', 'RE Engine', '', {'what': "RE Engine's frame limit at a fixed pointer", 'now': 'build', 'goal': 'engine', 'purpose': 'frame rate',
     'why': 'engine code other RE Engine games ship', 'blocked': 'Rise has not been verified with the engine matcher that finds Apollo Justice'}),
    ('k_locks', 'NLG', '', {'what': "Next Level Games' frame limiter target at a fixed address", 'now': 'build', 'goal': 'engine', 'purpose': 'frame rate',
     'why': "the studio's engine, which its other games ship", 'blocked': 'one game on that engine here'}),
    ('k_locks', 'Criterion', '', {'what': "Criterion's 60 fps mode, frame ticks and game step at fixed addresses", 'now': 'build', 'goal': 'engine', 'purpose': 'frame rate',
     'why': "the studio's engine, which its other games ship", 'blocked': 'one game on that engine here'}),
    ('k_ue', '', 'feae83dc9e9fb34c77d0a62f1fa9ae9f', {'what': "UE3's GMalloc setup skipped, the host allocator in (hle_uemalloc.c)", 'now': 'build', 'goal': 'game', 'purpose': 'address space',
     'why': "UE3 inlines the allocator's constructor into the GMalloc setup and has its own vtable layout (25 slots, 32-bit sizes), so the Unreal 4/5 discovery does not apply"}),
    ('k_nier_dr', '', '', {'what': "NieR's frame interval and dynamic-resolution floor at fixed addresses", 'now': 'build', 'goal': 'game', 'purpose': 'frame rate',
     'checked': "both releases' mains, where these rows were found; the global main's sites mapped into ASTRAL CHAIN and Bayonetta 1-3 (2026-11-09)",
     'why': "the game's own display object; the Asian release's function is the global one's 0x13c0 further on, so the rewriter's function match could give the host both releases' "
            "addresses. No PlatinumGames sibling shares the code: none of its sites has an exact match in ASTRAL CHAIN or Bayonetta 1-3 (nso_fnmap, 2026-11-09)",
     'kept': "1.0.3 (v131072) is the newest update of both releases and likely their last: a function match would serve no other build; the rewriter would also need matched rules that write fixups and declare capabilities, a new mechanism (2026-11-09)"}),
]
# Translator rules keyed by one shader's code hash: (the start of the rule's comment, entry)
SHADER_BINDING = [
    ('Tears of the Kingdom 1.4.3 visibility counter', {'what': 'one vertex shader\'s visibility counter (VertexCounterLowering)', 'now': 'game', 'goal': 'host', 'purpose': 'shaders',
     'why': 'a general lowering of subgroup ballots in vertex shaders (subgroups of one invocation: ballots, votes, lane ids and counts, refusing shuffles that exchange '
            'data between lanes) would cover any shader that counts that way',
     'checked': 'the shader-build logs of the 51 game builds on the game drive: no shader failed to translate or compile, none mentions a subgroup operation (2026-11-09)',
     'kept': 'one shader in one game, already handled; a general lowering is a chain change (every game\'s shaders rebuilt) for no measured gain: revisit when a vertex shader '
             'with subgroup operations fails in another game'}),
]
# Profile switches: (key, the start of its value ('' = any), entry). A key is per-game data, so `game`; its goal is `host` where it is the semantics every game should get
DEFAULT_SOON = 'a default for every game after `regress.py check` on the games'
SWITCH_BINDING = [
    ('mem_alias_align', '', {'what': "guest alias base alignment", 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'why': "the game's own allocator chooses windows by the base address's low bits; the host honors the profile's alignment without an offset patch"}),
    ('mem_39bit', '', {'what': "guest block kept below 2^39 on Mac", 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'why': "the game tags pointer bits 39 and above (`pointer & 0x7fffffffff`); macOS 27's VM layout cannot fit a 64 GB alias region below 2^39, so affected profiles opt into the largest alias region that fits there"}),
    ('draw_barriers', '', {'what': 'draw passes ordered by the game\'s own barriers', 'now': 'game', 'goal': 'host', 'purpose': 'frame rate', 'why': f'what NVN specifies: {DEFAULT_SOON}'}),
    ('mem_map_limit', '', {'what': 'MapPhysicalMemory limited to the application pool', 'now': 'game', 'goal': 'host', 'purpose': 'memory',
     'why': "Horizon's limit; off by default because Ace Attorney Investigations Collection maps a little more than its profile's 1 GB pool, which is the thing to fix"}),
    ('alloc_big_align', '', {'what': "StandardAllocator blocks of 64 KB and more aligned to 64 KB", 'now': 'game', 'goal': 'host', 'purpose': 'memory',
     'why': "the cause is a memory pool's GPU address, big-page aligned on hardware and the CPU address here: pool GPU addresses aligned as hardware does, or this alignment for every game"}),
    ('vconv_range', '', {'what': 'CPU vertex conversion over the vertices a draw reads', 'now': 'game', 'goal': 'host', 'purpose': 'power',
     'why': f'the same vertices as the whole range, for less work; DM_NVN_VCONV_CHECK checks it: {DEFAULT_SOON}'}),
    ('tex_flush_upload', '', {'what': 'CPU-written textures uploaded after a flush', 'now': 'game', 'goal': 'host', 'purpose': 'rendering',
     'why': 'unified memory semantics; off by default because a flushed range could cover an image a shader writes: tracking GPU writes would make it safe for every game'}),
    ('tex_dirty_upload', '', {'what': 'CPU-written textures uploaded without a flush', 'now': 'game', 'goal': 'host', 'purpose': 'rendering',
     'why': 'as tex_flush_upload, for pools the CPU writes without a flush'}),
    ('tex_copy_staging', '', {'what': 'record-time copy of CPU staging bytes at one verified buffer-to-texture upload site', 'now': 'build', 'goal': 'host', 'purpose': 'rendering',
     'why': 'a main build ID and return address identify one CPU upload site because NVN also supports GPU-written buffer-to-texture copies; tracking GPU-written ranges would make staging capture general'}),
    ('feedback_snap', '', {'what': 'draws that sample their own colour attachment read a snapshot', 'now': 'game', 'goal': 'host', 'purpose': 'rendering',
     'why': 'the replay could find such draws itself, at the cost of a pass split each'}),
    ('present_snap', '', {'what': 'present snapshots', 'now': 'game', 'goal': 'host', 'purpose': 'rendering', 'why': f'a setting the game was tested with: {DEFAULT_SOON}'}),
    ('pso_mtl4', '', {'what': 'MTL4Compiler pipelines on iOS', 'now': 'game', 'goal': 'host', 'purpose': 'rendering', 'why': f'a setting the game was tested with on an iPhone: {DEFAULT_SOON}'}),
    ('screen_aspect', '', {'what': 'a picture of a taller screen\'s own shape (DM_SCREEN_ASPECT)', 'now': 'game', 'goal': 'game', 'purpose': 'rendering',
     'why': "the output size is the host's, but the stubs that follow it (projections, layout panes, screen copies) are this build's code"}),
    ('game_env', 'DOTNET_GCRegionRange=', {'what': ".NET's garbage-collector region range", 'now': 'game', 'goal': 'game', 'purpose': 'address space', 'why': "measured for the game's regions"}),
    ('game_args', '+set r_swapInterval ', {'what': 'native id Tech gameplay rate', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate',
     'why': 'the profile selects the swap interval and adaptive tick ceiling by engine console variable name across builds'}),
    ('game_args', '-SwitchVirtualAddressSpaceSize=', {'what': "Unreal's engine address space", 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'why': 'the profile uses the Unreal startup option to leave room for later reservations measured for this game in the smaller alias layout'}),
    ('game_args', '--nn_thread_pool_max_size=', {'what': "W4 Games' Godot thread-pool limit", 'now': 'game', 'goal': 'game', 'purpose': 'memory',
     'why': 'the engine option limits the number of large worker stacks so the game has room in its allocator'}),
    ('stdalloc_cap', '', {'what': "StandardAllocator's address space", 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'why': "what the regions after it need, measured by the NSP script's region check, or 1 GB from its heap check; the host's cap is the default"}),
    ('shader_key_skip', '', {'what': 'control-section bytes left out of shader keys', 'now': 'game', 'goal': 'game', 'purpose': 'shaders',
     'why': "the engine shares one control section among shaders; leaving GLSLC's compile information out of every game's keys would change every shader key"}),
    ('ue_texture_pool', '', {'what': "Unreal's texture streaming pool", 'now': 'game', 'goal': 'game', 'purpose': 'memory', 'why': "the game's own budget, raised to its Windows value"}),
    ('snowdrop_pools', '', {'what': "Snowdrop's three page pools' compact address ranges for unentitled iOS", 'now': 'game', 'goal': 'game', 'purpose': 'address space',
     'why': "the rewriter gates the allocator in any build (snowdrop_pools.py) and hle_svc.c keeps the native 12 GB on Mac and entitled iOS; the compact sizes apply only to an unentitled iPhone's alias region, a platform limit"}),
    ('present_interval', '', {'what': 'one frame per display tick', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate', 'why': 'right only for games whose logic does not count frames'}),
    ('fps_hold', '', {'what': 'no frame held past the cap', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate', 'why': "the game's pacing"}),
    ('fps_target', '', {'what': 'frame rate target', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate', 'why': 'a choice per game'}),
    ('fps_max', '', {'what': '120 fps ceiling', 'now': 'game', 'goal': 'game', 'purpose': 'frame rate', 'why': 'enabled per game only after verifying its speed at 120 against 60 over the same inputs'}),
    ('ue_fps_cvar', '', {'what': "the game's own Unreal frame-limit variable", 'now': 'game', 'goal': 'game', 'purpose': 'frame rate', 'why': "the game's own variable, which its settings apply to t.MaxFPS; the rewriter finds it by name (ue_cvar.py)"}),
    ('perf_mode', '', {'what': 'Boost whatever the operation mode', 'now': 'game', 'goal': 'game', 'purpose': 'runtime', 'why': 'a combination a Switch 1 never reports: a choice per game'}),
    ('launch_param', '', {'what': 'the launch parameter its launcher program passes', 'now': 'game', 'goal': 'game', 'purpose': 'runtime',
     'why': "what another program of the application hands over with oe::ExecuteProgram, for one run alone"}),
    ('programs', '', {'what': 'the other programs of a game of several programs', 'now': 'game', 'goal': 'game', 'purpose': 'runtime', 'why': 'which programs a game has that this host can run: a fact of its files, the profiles that exist for them'}),
    ('program_of', '', {'what': 'the first program of the game this one belongs to', 'now': 'game', 'goal': 'game', 'purpose': 'runtime', 'why': 'as programs'}),
    ('jit_key_data', '', {'what': 'the bytes of a nn::jit request that make the request', 'now': 'game', 'goal': 'game', 'purpose': 'runtime', 'why': "the layout of the game's own request struct, for the image an iPhone serves"}),
    ('jit_route', '', {'what': 'a route for the nn::jit capture', 'now': 'game', 'goal': 'game', 'purpose': 'runtime', 'why': "the game's own menus, for the image an iPhone serves"}),
    ('jit_out_code', '', {'what': 'where a nn::jit output lists the code it made', 'now': 'game', 'goal': 'game', 'purpose': 'runtime', 'why': "the layout of the game's own output buffer, for the image an iPhone serves"}),
    ('op_mode', '', {'what': 'the operation mode at start', 'now': 'game', 'goal': 'game', 'purpose': 'runtime', 'why': "the game's controls (handheld: the touch screen instead of a gyro pointer)"}),
]


def classify(table, *keys):   # the entry of the first row whose keys each match (equal, or a prefix of the value, or '' for any)
    for r in table:
        if all(k == '' or (v or '').startswith(k) for k, v in zip(r[:-1], keys)): return r[-1]
    return None


def rel(p): return p.relative_to(REPO).as_posix()
def link(p, line=None): return f'[{p.name}{f":{line}" if line else ""}](../../{rel(p)}{f"#L{line}" if line else ""})'
def short(bid): return f'`{bid[:8]}…`'
def lineno(text, needle): i = text.find(needle); return text.count('\n', 0, i) + 1 if i >= 0 else None


def load(path, n):
    spec = importlib.util.spec_from_file_location(f'patches_doc_{n}', path)
    if spec is None or spec.loader is None: raise ImportError(f'cannot load {path}')
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


def games():
    return [game.Game(d) for d in sorted((REPO / 'dm/games').iterdir()) if (d / 'game.tsv').is_file()]


def build_rows(gs):   # {build ID: [(game, display version, module)]}
    out = {}
    for g in gs:
        for b in g.builds().values():
            for mod, bid in b.items():
                if mod != 'display': out.setdefault(bid, []).append((g, b['display'], mod))
    return out


OTHER_STEP = 0x200000
OTHER_BASE = 0x4000000   # Place matched dependencies 2 MiB apart, within branch reach of the primary function and the patch area.


def frame_step_sites(fn, base=0, others=(), found=None):   # (offset, reason) of each site a FRAME_STEP function (or a MATCH_FRAME_STEP stub, its function at base) writes, whether it marks a
    pos, puts = [0x6000000], []                    # render-scale stub, the sites in each of the rule's other functions ({label: [(offset, reason)]}) and the capabilities it declares
    def emit(w): pos[0] += 4
    at = {label: OTHER_BASE + i * OTHER_STEP for i, label in enumerate(others)}
    ctx = types.SimpleNamespace(here=lambda: pos[0], emit=emit, site=lambda off, orig: None, put=lambda off, words, why: puts.append((off, why)), state=0x9000000, render_scale=0, step_max=0, base=base,
                                others=at, found=found, capabilities=set(), fps_ready=False, address=lambda off, lo_off=None: 0,
                                unity_qs=(0, 0, 0, 4, 0), unity_target=0, ue_cvars={'t.MaxFPS': 0x1000})
    fn(ctx)
    in_others = {label: sorted((off - a, why) for off, why in puts if a <= off < a + OTHER_STEP) for label, a in at.items()}
    return sorted((off, why) for off, why in puts if off < OTHER_BASE), ctx.render_scale, in_others, sorted(ctx.capabilities)


def anchor_description(rule):
    if 'locate' in rule:
        return rule.get('anchor', 'its image-anchored locator')
    if 'calls' in rule:
        calls = rule['calls']
        if isinstance(calls, str):
            return f'the one function that calls `{calls}`'
        return 'the one function that calls ' + ' and '.join(f'`{s}`' for s in calls)
    return f'the unique {rule["size"]:#x}-byte function with the reviewed fingerprint'


def rule_locator(rule):
    if 'locate' in rule or 'calls' in rule:
        return 'structural'
    if 'find' in rule:
        return 'fingerprint + find'
    return 'fingerprint'


def rule_fns(rule):
    if 'functions' in rule:
        return sum(1 + int('called_by' in f) for f in rule['functions'])
    return 1 + int('called_by' in rule) + len(rule.get('others', ()))


def rule_fp_variants(rule):
    if 'functions' in rule:
        vals = []
        for f in rule['functions']:
            vals.append(len(f.get('fingerprints', ())))
            if 'called_by' in f:
                vals.append(len(f['called_by'].get('fingerprints', ())))
        return max(vals, default=1)
    others = rule.get('others', {})
    vals = [len(rule.get('fingerprints', ()))]
    if 'called_by' in rule:
        vals.append(len(rule['called_by'].get('fingerprints', ())))
    if isinstance(others, dict):
        vals.extend(len(v.get('fingerprints', ())) for v in others.values())
    return max(vals, default=1)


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
                loc = locs[-1]   # most fragile locator in the group
                fns = max(rule_fns(r) for r in rs)
                variants = sum(max(1, rule_fp_variants(r)) for r in rs) if 'fingerprint' in loc else len(rs)
                out.append((tbl, mname, name, loc, fns, variants))
    return out


def format_locator(loc, fns=1, variants=1):
    if 'fingerprint' not in loc:
        return f'`{loc}`'
    bits = []
    if fns > 1:
        bits.append(f'{fns} fns')
    if variants > 1:
        bits.append(f'{variants} variants')
    return f'`{loc}` ({", ".join(bits)})' if bits else f'`{loc}`'


def game_locators(m, es, n_host):
    """Auto-derived update-resilience summary for one game's patches."""
    groups = match_groups(m) if m else []
    by_loc = {}
    for _, _, _, loc, fns, variants in groups:
        prev = by_loc.get(loc)
        rank = (fns * variants, fns, variants)
        if prev is None or rank > (prev[0] * prev[1], prev[0], prev[1]):
            by_loc[loc] = (fns, variants)
    has_fixed = bool(n_host or any(e['now'] == 'build' for e in es))
    if m and not has_fixed:
        has_fixed = bool(getattr(m, 'OBS', {})) or any(
            getattr(m, fix, {}) and not getattr(m, mat, {})
            for fix, mat in (('CUTS', 'MATCH_CUTS'), ('FRAME_STEP', 'MATCH_FRAME_STEP'), ('STUBS', 'MATCH_STUBS'))
        )
    parts = [format_locator(loc, *by_loc[loc]) for loc in sorted(by_loc, key=LOCATOR_RANK.__getitem__)]
    if has_fixed:
        parts.append('`fixed`')
    return ', '.join(parts) if parts else '`runtime`'


def reviewed_sites(record):
    sites, _, others, _ = record
    head = ', '.join(f'`{off:+#x}`' for off, _ in sites)
    head += ' from the anchor' if any(off < 0 for off, _ in sites) else ' in it'
    tail = '; '.join(f'{label}: ' + ', '.join(f'`+{off:#x}`' for off, _ in items) for label, items in others.items() if items)
    return f'{head} ({tail})' if tail else head


def host_files():   # the host's tracked sources without its tests: what the build-ID scan below and the title-ID check (test_architecture.py) read
    tracked = subprocess.run(['git', 'ls-files', *HOST], cwd=REPO, capture_output=True, text=True, check=True).stdout.split('\n')
    files = sorted(REPO / f for f in set(tracked) if f)   # a set: ls-files lists a file in a merge conflict once per stage
    return [p for p in files if p.suffix in HOST_EXT and 'tests' not in p.relative_to(REPO).parts[2:]]


def host_rows(builds):   # {build ID: [(file, line, what)]}: rows and checks of the host keyed by a main build ID
    out = {}
    for p in host_files():
        table = None
        for n, line in enumerate(p.read_text(errors='replace').split('\n'), 1):
            m = re.search(r'\b(k_\w+)\s*\[\]\s*=', line)
            if m: table = m.group(1)
            if line.lstrip().startswith('}'): table = None
            for m in re.finditer(r'"([0-9a-f]{32})"', line):
                strings = re.findall(r'"([^"]*)"', line)
                what = TABLES.get(table, table) if table else 'build check'
                label = strings[1] if table == 'k_locks' and len(strings) > 1 else ''
                if label: what = f'{what}: {label}'
                e = classify(HOST_BINDING, table or '', label, m.group(1))
                if e is None: raise SystemExit(f'{rel(p)}:{n}: a build-keyed host row docs_patches.py HOST_BINDING does not classify')
                out.setdefault(m.group(1), []).append((p, n, what if m.group(1) in builds else f'{what} (a build no profile registers)', e))
    return out


def shader_rules():   # (file, line, comment) of translator rules keyed by a shader's code hash (64-hex literals in the C# tools)
    out = []
    for p in sorted((REPO / 'dm/gfx/tools').rglob('*.cs')):
        lines = p.read_text(errors='replace').split('\n')
        for n, line in enumerate(lines, 1):
            if not re.search(r'"[0-9A-Fa-f]{64}"', line): continue
            k = n - 1
            while k > 0 and not lines[k - 1].lstrip().startswith('//'): k -= 1
            j = k
            while j > 1 and lines[j - 2].lstrip().startswith('//'): j -= 1
            comment = ' '.join(l.strip().lstrip('/').strip() for l in lines[j - 1:k])
            c = re.split(r'(?<=[^.]\.) |: ', comment)[0] if comment else ''
            e = classify(SHADER_BINDING, c)
            if e is None: raise SystemExit(f'{rel(p)}:{n}: a translator rule docs_patches.py SHADER_BINDING does not classify')
            out.append((p, n, c, e))
    return out


def switches(gs):   # [(key, value, [games])] of every profile key set away from its default in game.py
    src = inspect.getsource(game.header) + '\n' + inspect.getsource(game.header_one)
    defaults = {}
    for k, d in re.findall(r'g\.(?:get|words)\(\s*[\'"](\w+)[\'"]\s*,\s*[\'"]([^\'"]*)[\'"]\s*\)', src): defaults.setdefault(k, d)
    out = {}
    for g in gs:
        for k, d in defaults.items():
            if k in NOT_SWITCHES or not g.values(k): continue
            v = ' '.join(g.values(k)[0])
            if v == d: continue
            out.setdefault((k, v), []).append(g)
    return sorted(((k, v, gl) for (k, v), gl in out.items()), key=lambda r: (len(r[2]), r[0], r[1]))


DUP = set()
def name(g): return g.get('name', g.id) + (f' ({g.id})' if g.id in DUP else '')
def note(g): return f'[{name(g)}](../../dm/games/{g.id}/README.md)'


def version(builds, bid, owner=None):   # "1.4.3 main" from the build rows (of the owning profile first)
    rows = [r for r in builds.get(bid, []) if owner is None or r[0].id == owner.id] or builds.get(bid, [])
    return f'{rows[0][1]} `{rows[0][2]}`' if rows else 'unregistered build'


def page():
    gs = games(); names = [g.get('name', g.id) for g in gs]; DUP.update(g.id for g in gs if names.count(g.get('name', g.id)) > 1)
    gs.sort(key=lambda g: name(g).casefold()); builds = build_rows(gs); host = host_rows(builds)
    files = {p.parent.name: p for p in sorted((REPO / 'dm/games').glob('*/patches.py'))}
    mods = {gid: load(p, n) for n, (gid, p) in enumerate(files.items())}
    sdk = load(SDK, 'sdk'); sdk_text = SDK.read_text()
    engine = load(ENGINE, 'engine')
    host_games = {}
    for bid, rows in host.items():
        for g, _, _ in builds.get(bid, []): host_games.setdefault(g.id, set()).add(bid)
    gaps = []   # (entry, where, the IDs of the games it reaches)
    watch = {}   # (name, loc, fns, variants) -> [where labels]
    loc_totals = {k: 0 for k in LOCATORS}
    multi_variant_fp = 0
    def record_match_groups(m, where_label):
        nonlocal multi_variant_fp
        for _, _, rname, loc, fns, variants in match_groups(m):
            loc_totals[loc] += 1
            if 'fingerprint' in loc:
                if variants > 1: multi_variant_fp += 1
                if variants >= 3 or fns >= 4:
                    key = (rname, loc, fns, variants)
                    w = watch.setdefault(key, [])
                    if where_label not in w: w.append(where_label)
    def gap(e):
        x = next((t for t in gaps if same(t[0]) == same(e)), None)
        if x is None: x = (e, [], set()); gaps.append(x)
        return x
    def bound(m, where, own=False):
        es = getattr(m, 'BINDING', None)
        if not es: raise SystemExit(f'{where}: no BINDING')
        for e in es:
            err = binding_error(e, own)
            if err: raise SystemExit(f'{where}: BINDING {err}')
        return es

    summary, sections = [], []
    for g in gs:
        m = mods.get(g.id)
        if not m and g.id not in host_games: continue
        text = files[g.id].read_text() if m else ''
        cuts, obs, fs, st, mc, mfs, mst, caps = (getattr(m, k, {}) for k in ('CUTS', 'OBS', 'FRAME_STEP', 'STUBS', 'MATCH_CUTS', 'MATCH_FRAME_STEP', 'MATCH_STUBS', 'CAPABILITIES'))
        bids = list(dict.fromkeys([*cuts, *obs, *fs, *st, *caps, *sorted(host_games.get(g.id, ()))]))
        n_fs = 0; lines = [f'### {name(g)}', '', f'{note(g)}, `{g.id}`' + (f', {link(files[g.id])}' if m else '') + '.', '']
        es = list(bound(m, rel(files[g.id]), own=True)) if m else []
        for b in sorted(host_games.get(g.id, ())):
            for _, _, _, e in host.get(b, []):
                if not any(same(x) == same(e) for x in es): es.append(e)
        for e in es:
            lines.append(f'- **{arrow(e)}**, {e["purpose"]}, {status(e)}, {checked(e)}: {e["what"]}. {reason(e)}')
            if e['now'] != e['goal']:
                _, where, ids = gap(e); ids.add(g.id)
                if note(g) not in where: where.append(note(g))
        if es: lines.append('')
        for bid in bids:
            lines.append(f'- **{version(builds, bid, g)}** {short(bid)}' + (f' ({link(files[g.id], lineno(text, repr(bid)))})' if bid in text else ''))
            for off, ob, nb, why in cuts.get(bid, []): lines.append(f'  - cut `+{off:#x}`: {why}')
            for off, gate, word, why in obs.get(bid, []): lines.append(f'  - gate {gate} at `+{off:#x}`: {why}')
            build_caps = set(caps.get(bid, ()))
            for table, label in ((fs, 'frame step'), (st, 'stub')):
                if bid not in table: continue
                sites, scale, _, controls = frame_step_sites(table[bid]); n_fs += len(sites)
                build_caps.update(controls)
                fold = len(sites) > 12
                if fold: lines += [f'  <details><summary>{len(sites)} {label.replace(" ", "-")} sites</summary>', '']
                for off, why in sites: lines.append(f'  - {label} `+{off:#x}`: {why}')
                if fold: lines += ['', '  </details>', '']
                if scale: lines.append('  - render scale stub (the launcher offers DM_RENDER_SCALE)')
            if build_caps: lines.append(f'  - launcher capabilities: {", ".join(sorted(build_caps))}')
            for p, n, what, _ in host.get(bid, []): lines.append(f'  - host {link(p, n)}: {what}')
        for module, rules in mc.items():
            for r in rules:
                if 'calls' in r or 'locate' in r:
                    lines.append(f'- **anchored cut** (`{module}` of builds without CUTS): {r["name"]}: {anchor_description(r)}')
                    continue
                fns = r.get('functions', [r]); ncut = sum(len(f['cuts']) for f in fns)
                lines.append(f'- **function-matched** (`{module}` of builds without CUTS): {r["name"]}: {len(fns)} function{"s" * (len(fns) > 1)}, {ncut} cut{"s" * (ncut > 1)}')
        for module, rules in mfs.items():
            for i, r in enumerate(rules):
                if 'find' in r or 'locate' in r:
                    got = [frame_step_sites(r['stub'], others=r.get('others', ()), found=f) for f in r['reviewed']]
                    n_fs += (len(got[0][0]) + sum(map(len, got[0][2].values()))) * (i == 0)
                    caps_a = sorted({cap for g in got for cap in g[3]})
                    cap_label = 'launcher capabilities on matching builds' if any(g[3] != caps_a for g in got) else 'launcher capabilities'
                    shown = list(dict.fromkeys(reviewed_sites(g) for g in got))
                    lines.append(f'- **anchored frame step** (`{module}` of builds without FRAME_STEP): {r["name"]}: {anchor_description(r)}, its sites checked in each build\'s code; '
                                 + 'on the reviewed builds ' + '; '.join(shown)
                                 + (f'; {cap_label}: {", ".join(caps_a)}' if caps_a else ''))
                    continue
                sites, _, in_others, fs_caps = frame_step_sites(r['stub'], others=r.get('others', {})); n_fs += (len(sites) + sum(map(len, in_others.values()))) * (i == 0)
                lines.append(f'- **function-matched frame step** (`{module}` of builds without FRAME_STEP): {r["name"]}: a function of {r["size"]:#x} bytes, '
                             + ', '.join(f'`+{off:#x}`' for off, _ in sites) + ' in it'
                             + ''.join(f'; {label}, a function of {r["others"][label]["size"]:#x} bytes, ' + ', '.join(f'`+{off:#x}`' for off, _ in got) + ' in it'
                                       for label, got in in_others.items())
                             + (f'; launcher capabilities: {", ".join(fs_caps)}' if fs_caps else ''))
        for module, rules in mst.items():
            seen_names = set()
            for r in rules:
                first_of_group = r['name'] not in seen_names
                seen_names.add(r['name'])
                if 'find' in r or 'locate' in r:
                    got = [frame_step_sites(r['stub'], others=r.get('others', ()), found=f) for f in r['reviewed']]
                    n_fs += (len(got[0][0]) + sum(map(len, got[0][2].values()))) * first_of_group
                    lines.append(f'- **anchored stub** (`{module}` of builds without STUBS): {r["name"]}: {anchor_description(r)}, '
                                 + 'on the reviewed builds ' + '; '.join(dict.fromkeys(reviewed_sites(g) for g in got)))
                    continue
                sites, _, in_others, _ = frame_step_sites(r['stub'], others=r.get('others', {}))
                n_fs += (len(sites) + sum(map(len, in_others.values()))) * first_of_group
                lines.append(f'- **function-matched stub** (`{module}` of builds without STUBS): {r["name"]}: a function of {r["size"]:#x} bytes, '
                             + ', '.join(f'`+{off:#x}`' for off, _ in sites) + ' in it'
                             + ('; native frame targets require the complete correction' if r.get('fps_required') else ''))
        sections += lines + ['']
        if m: record_match_groups(m, note(g))
        n_host = sum(len(host.get(b, [])) for b in bids)
        kinds = {}
        for e in es: kinds[arrow(e)] = kinds.get(arrow(e), 0) + 1
        summary.append(f'| [{name(g)}](#{slug(name(g))}) | {sum(map(len, cuts.values()))} | {sum(map(len, obs.values()))} | {n_fs} | '
                       f'{sum(len(v) for v in mc.values())} | {n_host} | {", ".join(k + (f" ×{n}" if n > 1 else "") for k, n in kinds.items())} | '
                       f'{game_locators(m, es, n_host)} |')

    record_match_groups(sdk, link(SDK))
    record_match_groups(engine, link(ENGINE))

    orphans = [f'- {short(bid)}: {link(p, n)}: {what}' for bid, rows in host.items() if bid not in builds for p, n, what, _ in rows]
    sdk_bind = bound(sdk, rel(SDK))
    for e in sdk_bind:   # the games that ship the builds an entry names (by their first 8 hex digits)
        if e['now'] == e['goal']: continue
        _, where, ids = gap(e); where.append(link(SDK))
        for b in re.findall(r'\b[0-9a-f]{8}\b', e['what']): ids.update(g.id for bid, rows in builds.items() if bid.startswith(b) for g, _, mod in rows if mod == 'sdk')
    shaders = shader_rules()
    for p, n, c, e in shaders:
        if e['now'] != e['goal']: gap(e)[1].append(link(p, n))
    sw = []
    for k, v, gl in switches(gs):
        e = classify(SWITCH_BINDING, k, v)
        if e is None: raise SystemExit(f'profile key {k} {v}: a switch docs_patches.py SWITCH_BINDING does not classify')
        sw.append((k, v, gl, e))
        if e['now'] != e['goal']:
            _, where, ids = gap(e); ids.update(g.id for g in gl)
            where.append(f'`{k}`: ' + ', '.join(note(g) for g in gl))
    gaps.sort(key=payoff)
    n_unreviewed = sum(e['goal'] == UNREVIEWED for e, _, _ in gaps)
    n_fixed_gaps = sum(1 for e, _, _ in gaps if e['now'] == 'build')
    watch_rows = sorted(watch.items(), key=lambda kv: (-(kv[0][2] * kv[0][3]), -kv[0][2], -kv[0][3], kv[0][0].casefold()))

    sdk_lines = []
    for bid, cuts in getattr(sdk, 'CUTS', {}).items():
        shipped = sorted({f'{name(g)} {disp}' for g, disp, mod in builds.get(bid, []) if mod == 'sdk'})
        sdk_lines.append(f'- **sdk** {short(bid)} ({link(SDK, lineno(sdk_text, repr(bid)))}): ' + (', '.join(shipped) if shipped else 'no profile registers this build: see the comment above it'))
        for off, ob, nb, why in cuts: sdk_lines.append(f'  - cut `+{off:#x}`: {why}')
    rule_lines, comment = [], ''
    sdk_kinds = {'node': 'node area 1 GB → 62 MB', 'align': 'regions of 4 MB and more aligned to 2 MB, as SDK 20', 'vamm': sdk.old_vamm}
    block = sdk_text[sdk_text.find("MATCH_CUTS = {'sdk'"):]
    for line in block.split('\n')[1:]:
        s = line.strip()
        if s.startswith('#'): comment = (comment + ' ' if comment else '') + s.lstrip('# ')
        elif kind := sdk_kinds.get(s.partition('(')[0]):
            rule_lines.append(f'- {kind}: {comment}'); comment = ''
        elif s.startswith(']}'): break
    n_rules = sum(len(v) for v in getattr(sdk, 'MATCH_CUTS', {}).values())
    assert len(rule_lines) == n_rules, f'sdk_patches.py MATCH_CUTS: {len(rule_lines)} commented rules of {n_rules}'

    L = ['# Game-specific patches', '',
         'Every piece of code that runs for one game and not the others: the rewriter\'s patches of a game\'s builds (`dm/games/<id>/patches.py`, keyed by NSO build ID: '
         '[rewriter](../reference/rewriter.md)), the host\'s rows keyed by a game\'s build ID, the SDK cuts of the Nintendo SDK builds the games ship, translator rules keyed by one '
         'shader\'s code, and the profile keys that switch host behaviour. Each patch\'s reason is the one in its source; why it is needed, and what was measured, is in the game\'s note. '
         'Each patch states its binding: what it depends on now, the loosest it could depend on (its goal), its purpose and why ([Binding](#binding)); the [gaps](#gaps) are the work list. '
         'Offsets are from the module\'s start. Generated by `dm/tools/docs_patches.py` from those sources (a patch file\'s `BINDING`; the host rows\', translator rules\' and profile '
         'switches\' entries in `docs_patches.py`): change the source, then run it.', '',
         '## Binding', '',
         'A patch\'s binding is what its correctness is anchored to, from the loosest. A patch is good design when its binding is the loosest that is correct (AGENTS.md prefers general '
         'fixes); the rules are in GitHub issue #635.', '',
         '| Binding | Anchored to | Found by | Survives |', '|---|---|---|---|',
         *[f'| `{b}` | {a} | {f} | {s} |' for b, (a, f, s) in BINDINGS.items()], '',
         '- Status: **at goal** (the binding now is the goal), **gap** (it could be looser: the work list), **blocked** (a gap with the reason it cannot close yet), **kept** (a gap left '
         'open on purpose, with the decision) or **unreviewed** (a game\'s own build-bound patch whose goal nobody has judged yet, which a bring-up may leave rather than guess).',
         '- Locators fail closed: a patch that finds its place in the binary (a function fingerprint, a registered name, a string) applies only where it finds exactly one match with '
         'its assumptions checked, and changes nothing otherwise, with a red line where it was expected to match (a profile\'s own `MATCH_CUTS`, a host search) and a plain one where a '
         'module may not need it (an SDK-wide rule). That is what makes a looser binding safe on builds nobody has seen ([function-matched cuts](../reference/rewriter.md#function-matched-cuts-for-unregistered-builds)).',
         '- Evidence: **checked** (what was checked on game files, and when) or **judgement** (the goal is reasoned from the code and notes, not checked on game files).',
         f'- Purposes: {", ".join(PURPOSES)}.', '',
         '### Update resilience (locators)', '',
         'Scope (`Binding`) and update resilience (`Locator`) are tracked separately. A `game`-bound patch that hashes 20 whole functions still breaks on updates when the compiler '
         'moves blocks or changes a direct callee; a `structural` locator survives those changes. Every locator below is derived automatically from the patch code (no extra field in `BINDING`):', '',
         '| Locator | Finds its target by | Survives |', '|---|---|---|',
         *[f'| `{k}` | {h} | {s} |' for k, (h, s) in LOCATORS.items()], '',
         '## Gaps', '',
         'Every patch bound tighter than it could be: the open gaps, then the blocked, kept and unreviewed ones; in each, those reaching the most games first (the games whose profiles '
         'register the builds it touches), then those farthest from their goal.' + (f' {n_unreviewed} patch{"es have" if n_unreviewed > 1 else " has"} no reviewed goal yet.' if n_unreviewed else ''), '',
         '| Now → goal | Patch | Purpose | Status | Evidence | Games | Where | Why |', '|---|---|---|---|---|---|---|---|',
         *[f'| {arrow(e)} | {e["what"]} | {e["purpose"]} | {status(e)} | {checked(e)} | {len(ids) or "—"} | {"; ".join(w)} | {e["why"]} |' for e, w, ids in gaps], '',
         '## Fingerprint watch list', '',
         f'High-fanout (4+ functions) or multi-variant (3+ variants) exact-fingerprint patch groups across `dm/games/*/patches.py`, {link(SDK)} and {link(ENGINE)}, sorted by '
         f'functions × variants. Across all patch files: {n_fixed_gaps} `fixed` (`build`-bound) patches, {loc_totals["fingerprint"] + loc_totals["fingerprint + find"]} '
         f'`fingerprint` / `fingerprint + find` groups ({multi_variant_fp} already carrying multiple variants), and {loc_totals["structural"]} `structural` groups. '
         'These are not automatically wrong — a 1-function fingerprint on a finished game is fine — but high-fanout or actively updated titles here are the best candidates for structural locators.', '',
         '| Locator | Functions | Variants | Patch | Where |', '|---|---:|---:|---|---|',
         *[f'| `{loc}` | {fns} | {variants} | {rname} | {", ".join(where)} |' for (rname, loc, fns, variants), where in watch_rows], '',
         '## Summary', '',
         '| Game | Cuts | Gates | Frame-step and stub sites | Function-matched rules | Host rows | Binding | Locator |', '|---|---|---|---|---|---|---|---|',
         *summary, '',
         '## Games', '', *sections,
         '## SDK cuts', '',
         f'Cuts of Nintendo SDK `sdk` builds ({link(SDK)}), applied to every game that ships the build. They fit the SDK\'s address-space layout into an iPhone\'s guest block. The '
         'games listed are those whose profile registers the build.', '',
         *[f'- **{arrow(e)}**, {e["purpose"]}, {status(e)}, {checked(e)}: {e["what"]}. {reason(e)}' for e in sdk_bind], '',
         *sdk_lines, '',
         '### SDK-wide function-matched rules', '',
         'Applied to the `sdk` of any build without CUTS, found by function fingerprint ([function-matched cuts](../reference/rewriter.md#function-matched-cuts-for-unregistered-builds)):', '',
         *rule_lines, '',
         *(['## Host rows of builds no profile registers', '', 'Dead code unless such a build is run; a candidate for removal, or for a build row in its profile.', '', *orphans, ''] if orphans else []),
         '## Translator rules keyed by a shader\'s code', '',
         *[f'- {link(p, n)}: {c} (**{arrow(e)}**, {status(e)}: {e["why"]})' for p, n, c, e in shaders], '',
         '## Profile switches', '',
         'Profile keys (`game.tsv`) whose value changes what the host does, set away from their default ([keys](../../dm/games/README.md)); the rarest first. Sizes, layouts and the '
         'controller layout are left out.', '',
         '| Key and value | Games | Binding | Why |', '|---|---|---|---|',
         *[f'| `{k} {v}` | {", ".join(note(g) for g in gl)} | {arrow(e)}, {status(e)} | {e["why"]} |' for k, v, gl, e in sw], '']
    return '\n'.join(L).rstrip() + '\n'


def slug(h):
    from docs_symptoms import slug as s
    return s(h)


if __name__ == '__main__':
    text = page()
    if '--check' in sys.argv[1:]:
        if OUT.read_text() != text: sys.exit(f'{rel(OUT)} is out of date: run dm/tools/docs_patches.py')
        print(f'{rel(OUT)} is current')
    else:
        OUT.write_text(text)
        print(f'{rel(OUT)}: {text.count("### ")} games')
