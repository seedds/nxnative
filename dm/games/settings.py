#!/usr/bin/env python3
# The iOS launcher's settings for one game, from settings.tsv (its header describes the columns): the rows whose condition holds for the game, with the game's defaults, as JSON.
# build_ipa.sh writes it into the app as dm/launcher.json; Launcher.swift draws the screen from it (an app without the file starts the game at once).
# Usage: settings.py <game id> <rewritten modules dir> <control.nacp> <out.json> [other rewritten module dirs...]   (DM_GAMES_DIR finds provisional profiles, as in game.py; build:<VAR> defaults come from the environment;
#   GFXAPI is the packer's graphics API, SETTINGS_PLATFORM the app's platform: ios (default) or mac, whose launcher is the Mac front end)
import json, os, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE)); sys.path.insert(0, str(HERE.parent / 'tools'))
import game, nacp, nso_syms

SECTIONS = ('Game', 'Controls', 'Performance')   # headings on the single settings screen
SCHEMA = 1   # launcher.json's version (docs/launcher.schema.json); it grows only by optional fields, so a reader of 1 reads every 1
# The Frame rate row's choices that set more than one variable: {platform: {choice: {VAR: value}}}, written into the row as env_set and applied whole by the
# launcher (LauncherSettings.swift applyChoiceEnv). The row's own variable stays the host's cap (DM_FPS_TARGET=0: none). A pacer choice runs display mode
# (one present per display tick) with the display link off, so the present pacer's clock is what paces the frames:
#   120  the host wakes each frame at a 120 fps deadline and presents it at once. A 160 Hz panel's 6.25 ms refreshes do not divide the 8.333 ms period
#        (1.333 refreshes), and presentAfterMinimumDuration rounds every frame up to a whole refresh (12.5 ms), which measured 80 fps; the pacer advances
#        a deadline by exactly 1/120 s instead, so frames land on 6.25 / 12.5 / 12.5 ms and average 120.
#   60   the same at 12.5 / 18.75 ms, where the minimum-duration hold measured 57.9 fps. Only for a profile that declares the pacer (fps_present 120):
#        a game whose 60 is its own engine cap keeps DM_FPS_TARGET=60.
#   uncapped  the pacer off (DM_PRESENT_HZ=0): macOS only, since it is the profiling switch DM_PRESENT_HZ documents and no measured result backs it
#        on a phone. A choice without an entry sets its row's env alone.
FPS_CHOICE_ENV = {
    'mac': {
        '60': {'DM_FPS_TARGET': '0', 'DM_PRESENT_INTERVAL': 'display', 'DM_PRESENT_HZ': '60', 'DM_PRESENT_LINK': '0', 'DM_PRESENT_SCREEN': '0'},
        '120': {'DM_FPS_TARGET': '0', 'DM_PRESENT_INTERVAL': 'display', 'DM_PRESENT_HZ': '120', 'DM_PRESENT_LINK': '0', 'DM_PRESENT_SCREEN': '0'},
        'uncapped': {'DM_FPS_TARGET': '0', 'DM_PRESENT_INTERVAL': 'display', 'DM_PRESENT_HZ': '0', 'DM_PRESENT_LINK': '0', 'DM_PRESENT_SCREEN': '0'},
    },
}
# The meta column's keys, each with the pattern its value must match. A key is added here, in docs/frontends.md and in
# docs/launcher.schema.json together (test_launcher_settings.py checks that the three agree); a reader ignores keys it does not know
META = {
    'level': r'basic',                       # a setting a front end shows first; without it, the front end decides
    'needs': r'DM_[A-Z0-9_]+=[^;=]+',        # <VAR>=<value>: a sub-setting, drawn only while the row that sets <VAR> has that value
}


def meta(text, n):
    """The meta column as {key: value}: key=value pairs separated by ;, each key from META once, its value matching its pattern"""
    out = {}
    for pair in filter(None, (p.strip() for p in text.split(';'))):
        key, eq, value = pair.partition('=')
        if not eq or key not in META: sys.exit(f'settings.tsv:{n}: unknown meta key {pair!r} (keys: {", ".join(META)})')
        if key in out: sys.exit(f'settings.tsv:{n}: meta key {key} given twice')
        if not re.fullmatch(META[key], value): sys.exit(f'settings.tsv:{n}: meta {key}={value!r} does not match {META[key]}')
        out[key] = value
    return out


def render_base(g):
    """The profile's render_base ("<w>x<h> <w>x<h>": the 3D views' base size docked, then handheld, which DM_RENDER_SCALE scales) as
    {"docked": [w, h], "handheld": [w, h]}, for a front end to show the render scale in pixels; None when the profile has none"""
    v = g.get('render_base', '')
    if not v: return None
    m = re.fullmatch(r'\s*(\d+)x(\d+)\s+(\d+)x(\d+)\s*', v)
    if not m: sys.exit(f'{g.id}: render_base is "<w>x<h> <w>x<h>" (docked, then handheld): {v}')
    return {'docked': [int(m[1]), int(m[2])], 'handheld': [int(m[3]), int(m[4])]}


def rows():
    for n, line in enumerate((HERE / 'settings.tsv').read_text(encoding='utf-8').splitlines(), 1):
        if not line.strip() or line.startswith('#'): continue
        c = line.split('\t')
        if len(c) not in (7, 8, 9): sys.exit(f'settings.tsv:{n}: 7 to 9 columns expected, {len(c)} found')
        if c[5] not in SECTIONS: sys.exit(f'settings.tsv:{n}: unknown section: {c[5]}')
        yield n, c + [''] * (9 - len(c))


def fixups_keys(path):   # '# KEY<TAB>value' header rows of a rewriter table, as {KEY: value}
    if not path.is_file(): return {}
    return {m[1]: m[2].strip() for m in re.finditer(r'^# (\w+)\t(.*)$', path.read_text(encoding='utf-8'), re.M)}


UNKNOWN_LANGUAGES = 'This game\'s files do not list its languages, so some of these may not be in the game. It may then show another one.'


def game_modules(folder):   # main and the NROs nro.tsv lists, the modules loader.c dm_game_imports reads
    folder = Path(folder)
    names, table = ['main'], folder / 'nro.tsv'
    if table.is_file():
        names += [w[0] for w in (l.split() for l in table.read_text(encoding='utf-8').splitlines()) if w and not w[0].startswith('#') and w[0] != 'refused']
    return [p for p in (folder / f'{n}.patched.bin' for n in names) if p.is_file()]


def sdk_modules(folder):   # sdk and subsdk<N> modules, as loader.c dm_sdk_modules reads them
    folder = Path(folder)
    mods = [p for p in folder.glob('*.patched.bin') if re.fullmatch(r'(?:sdk|subsdk\d+)\.patched\.bin', p.name)]
    return sorted(mods, key=lambda p: (0 if p.name == 'sdk.patched.bin' else 1, 0 if p.name == 'sdk.patched.bin' else int(p.name[6:-12])))


def build(gid, patched, control, other_programs=()):
    platform = os.environ.get('SETTINGS_PLATFORM') or 'ios'
    if platform not in ('ios', 'mac'): sys.exit(f'SETTINGS_PLATFORM must be ios or mac: {platform}')
    g = game.load(gid)
    macros = dict(re.findall(r'^#define (DM_GAME_\w+) (.*)$', game.header_one(g), re.M))   # the host's own defaults, as it is compiled for this game
    keys = fixups_keys(Path(patched) / 'main.fixups.tsv')
    mac_mic = platform == 'mac' and nso_syms.audio_input_capable(
        p for folder in (patched, *other_programs) for p in Path(folder).glob('*.patched.bin'))
    vi_hdr, vi_res = [], []   # read once, when a row asks: main is large
    have = nacp.languages(control)
    langs = [(c, n) for c, n in nacp.LANGUAGES if not have or c in have]   # no list (a dump or a NUP has no control data, none of its packages may): any language may be the game's, as DM_LANG and the NSP script's check take it

    def macro(name, n):
        if name not in macros: sys.exit(f'settings.tsv:{n}: no {name} in the game profile header (game.py header)')
        return macros[name].strip('"')

    def shown(cond, n):
        if '|' in cond: return any(shown(c, n) for c in cond.split('|'))   # a|b: either holds ('|' binds looser than '&': a|b&c is a or (b and c))
        if '&' in cond: return all(shown(c, n) for c in cond.split('&'))
        if cond == 'always': return True
        if cond == 'mac-mic': return mac_mic
        if cond == 'vi-hdr':
            if not vi_hdr: vi_hdr.append(nso_syms.imports_prefix((m for folder in (patched, *other_programs) for m in game_modules(folder)), '_ZN2nn2vi21QueryDisplayHdrStatus'))
            return vi_hdr[0]
        if cond == 'vi-res':
            if not vi_res:
                found = False
                for folder in (patched, *other_programs):
                    mods = game_modules(folder)
                    if nso_syms.imports_prefix(mods, '_ZN2nn2vi31QueryDisplayBufferMaxResolution'):
                        found = True; break
                    if nso_syms.imports_prefix(mods, '_ZN2nn2vi12ListDisplays') and any(
                            b'spec: Ounce' in p.read_bytes() for p in sdk_modules(folder)):
                        found = True; break
                vi_res.append(found)
            return vi_res[0]
        if cond == 'languages>1': return len(langs) > 1
        if cond.startswith('fixups:'): return cond[7:] in keys
        if cond.startswith('gfxapi:'): return os.environ.get('GFXAPI', '') == cond[7:]
        if cond.startswith('platform:'): return platform == cond[9:]
        m = re.fullmatch(r'(DM_GAME_\w+)(!=|==)(.*)', cond)
        if m: return (macro(m[1], n) == m[3]) == (m[2] == '==')
        sys.exit(f'settings.tsv:{n}: unknown condition {cond}')

    def value(d, n):
        if '|' in d:
            parts = d.split('|')
            if len(parts) != 2 or not all(parts): sys.exit(f'settings.tsv:{n}: platform default is <ios>|<mac>: {d}')
            d = parts[0] if platform == 'ios' else parts[1]
        if d.startswith('DM_GAME_'): return macro(d, n)
        if d.startswith('build:'):
            v = os.environ.get(d[6:], '')
            return {'YES': '1', 'NO': '0', '': '0'}.get(v, v)   # build_ipa.sh's yes / no switches
        return d

    def takes(kind, values):   # the values a row's variable can take, for needs; None when any (a range, the game's languages)
        if kind == 'toggle': return {'1', '0'} if values == '-' else set(values.split('/'))
        if kind == 'choice' and values != 'languages': return {v.split('?', 1)[0].split('=', 1)[0] for v in values.split(',')}
        return None

    def offered(v, n):   # value=label?cond: an option only some games or platforms have (cond as shown() takes it, & and |)
        parts = v.split('?', 1)
        return len(parts) == 1 or shown(parts[1], n)

    out, table, base = [], {r[1][0]: takes(r[1][1], r[1][2]) for r in rows()}, render_base(g)
    for n, (var, kind, values, default, cond, section, label, note, extra) in rows():
        m = meta(extra, n)
        if 'needs' in m:
            need, want = m['needs'].split('=', 1)
            if need not in table: sys.exit(f'settings.tsv:{n}: needs names a variable no row sets: {m["needs"]}')
            can = table[need]
            if can is not None and want not in can: sys.exit(f'settings.tsv:{n}: needs a value {need} never takes: {want} (it takes {", ".join(sorted(can))})')
        if not shown(cond, n): continue
        s = {'env': var, 'kind': kind, 'section': section, 'label': label, 'note': note, 'default': value(default, n), **m}
        if var == 'DM_RENDER_SCALE' and base: s['base'] = base   # the render scale in pixels, for the console mode chosen
        if kind == 'choice':
            opts = [list(l) for l in langs] if values == 'languages' else [v.split('?', 1)[0].split('=', 1) for v in values.split(',') if offered(v, n)]
            if any(len(o) != 2 for o in opts): sys.exit(f'settings.tsv:{n}: choice values are value=label,...')
            if s['default'] not in [o[0] for o in opts]: s['default'] = opts[0][0]   # a default the game does not offer (a language it lacks): its first
            s['options'] = opts
            if var == 'DM_FPS_TARGET':
                # the choices that set more than one variable (FPS_CHOICE_ENV); every other choice sets its row's env alone.
                # 60 and 120 are pacer choices only where the profile declares the pacer's own rate (fps_present 120): a game
                # checked at 120 through its own engine limiter (fps_max 120, no fps_present) keeps DM_FPS_TARGET for both.
                present = macro('DM_GAME_FPS_PRESENT', n) == '120'
                sets = FPS_CHOICE_ENV.get(platform, {})   # iOS has no pacer choice today: its 120 needs a ProMotion device result
                extra = {o[0]: sets[o[0]] for o in opts
                         if o[0] in sets and (o[0] not in ('60', '120') or present)}
                if extra: s['env_set'] = extra
            if values == 'languages' and not have: s['note'] = UNKNOWN_LANGUAGES
        elif kind == 'range':
            lo, hi, st = (float(x) for x in values.split(':'))
            if var == 'DM_RENDER_SCALE' and keys.get('RENDER_SCALE', '1') != '1':   # a stub that also raises the size: up to its largest scale (the rewriter's RENDER_SCALE, hex as every header value)
                hi = float(int(keys['RENDER_SCALE'], 16))
            s.update(min=lo, max=hi, step=st)
        elif kind == 'toggle':
            if s['default'] not in ('0', '1'): sys.exit(f'settings.tsv:{n}: a toggle defaults to 0 or 1: {s["default"]}')
            on_off = ['1', '0'] if values == '-' else values.split('/')
            if len(on_off) != 2 or not all(on_off) or on_off[0] == on_off[1]: sys.exit(f'settings.tsv:{n}: toggle values are - or <on>/<off>: {values}')
            s.update(on=on_off[0], off=on_off[1], default=on_off[0] if s['default'] == '1' else on_off[1])   # the default as the value the variable takes
        else: sys.exit(f'settings.tsv:{n}: unknown kind {kind}')
        out.append(s)
    return {'schema': SCHEMA, 'game': g.id, 'settings': out}


if __name__ == '__main__':
    if len(sys.argv) < 5: sys.exit('usage: settings.py <game id> <rewritten modules dir> <control.nacp> <out.json> [other rewritten module dirs...]')
    d = build(*sys.argv[1:4], other_programs=sys.argv[5:])
    Path(sys.argv[4]).write_text(json.dumps(d, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    print(' '.join(s['env'] for s in d['settings']))
