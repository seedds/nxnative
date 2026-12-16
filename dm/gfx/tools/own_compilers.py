#!/usr/bin/env python3
# dmsh_build.py as a player's Mac runs it: the NSP script builds the shader libraries through this file. dmsh_build.py stops when any tool differs from dmsh_chain.lock;
# the translator (dmsh_xlate_bin) and bundled SPIRV-Cross must match the lock. For the Metal compilers (macOS and iOS), dmsh_chain.lock records the recommended (tested)
# compiler; player builds require at least MIN_METAL_VERSION (MIN_XCODE_VERSION). A compiler at or above the minimum that differs from the lock proceeds with a note naming
# the actual, minimum and recommended versions (issue #242 reported corruption with an untested compiler; its role remains unconfirmed). A compiler below the minimum (or
# unparseable) stops the build with installation instructions unless DM_ALLOW_OTHER_METAL=1 (the NSP script's --allow-other-metal). Either way, the lock and chain version
# stay unchanged, and the shader and variant caches keep separate entries keyed by the actual compiler and its SDK.
# A missing tool, another translator or another SPIRV-Cross always fails (a missing iOS compiler only when the build compiles for iOS). On the maintainer's Mac dmsh_build.py
# keeps the strict check, and CI runs --check-metal --strict against the lock. This wrapper is not part of the chain version.
# Usage: own_compilers.py <dmsh_build.py arguments>   (the environment as for dmsh_build.py)
#        own_compilers.py --check-metal [--strict]    only the Metal compiler check: exit 1 when it would stop the build (--strict requires the exact tested compiler in dmsh_chain.lock)
import os, re, sys, runpy, subprocess
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); import dmsh_chain, tool_lock
OWN = re.compile(r'(metal_macosx|metal_iphoneos): lock (.*) / actual (?!missing$)(.*)')   # a missing compiler still stops the build
METAL_VER = re.compile(r'\bApple metal version (\d+(?:\.\d+)+)(?:\s+\(metalfe-(\d+(?:\.\d+)+)\))?')
ALLOW = 'DM_ALLOW_OTHER_METAL'
MIN_XCODE_VERSION = '27.0'   # the oldest Xcode whose SDK and Metal toolchain build the host and shader chain
MIN_METAL_VERSION = '32023.920'   # minimum accepted Apple metal / metalfe version for player builds
MIN_METAL_TUPLE = tuple(int(p) for p in MIN_METAL_VERSION.split('.'))
XCODE_VERSION = '27.2'   # the recommended (tested) Xcode whose Metal compiler dmsh_chain.lock records; README.md names it too
XCODE = f'Xcode {XCODE_VERSION} (macOS 26.6 or later)'
XCODE_APP = f'/Applications/Xcode-{XCODE_VERSION}.app'   # the name the message suggests for it beside a newer Xcode.app
strict = tool_lock.check_tools

def allowed(): return os.environ.get(ALLOW) == '1'

def parse_metal_version(text):
    """Parse 'Apple metal version <v> (metalfe-<v.p>)' into an integer tuple (preferring metalfe when present), or None when unparseable."""
    m = METAL_VER.search(text or '')
    if not m: return None
    return tuple(int(p) for p in (m.group(2) or m.group(1)).split('.'))

def meets_minimum(text, minimum=MIN_METAL_TUPLE):
    """True when text names an Apple metal version at or above minimum (zero-padded tuple comparison)."""
    ver = parse_metal_version(text)
    if ver is None: return False
    n = max(len(ver), len(minimum))
    return ver + (0,) * (n - len(ver)) >= minimum + (0,) * (n - len(minimum))

def metal_version(sdk):   # as tool_lock.tools_now records it: the first line of metal --version, 'missing' without one
    r = subprocess.run(['xcrun', '-sdk', sdk, 'metal', '--version'], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout:
        r = subprocess.run(['xcrun', '--kill-cache', '-sdk', sdk, 'metal', '--version'], capture_output=True, text=True)
    return (r.stdout.splitlines() or ['missing'])[0]

def selected_xcode():   # ' (selected: Xcode 27.3 in /Applications/Xcode.app/Contents/Developer)', '' when it cannot be read; both tools follow DEVELOPER_DIR as xcrun does
    try:
        dev = subprocess.run(['xcode-select', '-p'], capture_output=True, text=True).stdout.strip()
        ver = (subprocess.run(['xcodebuild', '-version'], capture_output=True, text=True).stdout.splitlines() or [''])[0]
    except OSError: return ''
    return f' (selected: {ver or "no Xcode"} in {dev})' if dev else ''

def other_metal_message(metal, *, strict=False):
    """The stop message for Metal compilers rejected by the check: [(lock key, tested, actual)]. Each Xcode downloads and uses its own Metal toolchain (a system asset),
    whatever the macOS version, so with another Xcode selected -downloadComponent fetches that Xcode's compiler again: the target Xcode must be selected first (GitHub issue #717)"""
    if strict:
        lead = '[RED] this Mac\'s Metal compiler is not the recommended tested one (dm/gfx/tools/dmsh_chain.lock): '
        detail = '; '.join(f'{k} {now} (recommended/tested: {want})' for k, want, now in metal)
    else:
        lead = f'[RED] this Mac\'s Metal compiler is below the minimum {MIN_METAL_VERSION} (Xcode {MIN_XCODE_VERSION}): '
        detail = '; '.join(f'{k} {now} (minimum: {MIN_METAL_VERSION}; recommended/tested: {want})' for k, want, now in metal)
    return (lead + detail +
            f'. Untested compilers are unsupported (GitHub issue #242). The Metal compiler is the selected Xcode\'s{selected_xcode()}: install {XCODE} '
            f'(recommended; minimum Xcode {MIN_XCODE_VERSION}) from https://developer.apple.com/download/all/ (beside another Xcode, as {XCODE_APP}), '
            f'select it (sudo xcode-select -s {XCODE_APP}, or DEVELOPER_DIR={XCODE_APP}/Contents/Developer for one build), '
            f'then download its Metal toolchain (xcodebuild -downloadComponent MetalToolchain), '
            f'or set {ALLOW}=1 (the NSP script\'s --allow-other-metal) to build with this one anyway')

def untested_metal_note(metal, *, override=False):
    """The note printed when proceeding with a Metal compiler that differs from the recommended tested lock."""
    return ('note: built with this Mac\'s compilers, not the recommended tested one (dmsh_chain.lock): ' +
            '; '.join(f'{k} {now} (minimum: {MIN_METAL_VERSION} / Xcode {MIN_XCODE_VERSION}; recommended/tested: {want} / Xcode {XCODE_VERSION})' for k, want, now in metal) +
            (f' ({ALLOW}=1)' if override else ''))

def other_metal():
    """The Metal compilers (macOS, iOS) that differ from the lock and are present: [(lock key, tested, actual)]; a missing one is dmsh_build.py's to report"""
    with open(dmsh_chain.LOCK) as f: want = dict(l.rstrip('\n').split('\t', 1) for l in f if '\t' in l and not l.startswith('#'))
    out = []
    for sdk in ('macosx', 'iphoneos'):
        now = metal_version(sdk)
        if now != 'missing' and now != want.get('metal_' + sdk): out.append(('metal_' + sdk, want.get('metal_' + sdk), now))
    return out

def inspect_metal(*, strict=False):
    """Evaluate present Metal compilers against the minimum and recommended lock. Returns (stop_msg, note_msg)."""
    metal = other_metal()
    if not metal: return '', ''
    if strict: return other_metal_message(metal, strict=True), ''
    below = [row for row in metal if not meets_minimum(row[2])]
    if below and not allowed(): return other_metal_message(below), ''
    return '', untested_metal_note(metal, override=bool(below and allowed()))

def check_metal(*, strict=False):   # --check-metal: the stop message, '' when the build may go on
    return inspect_metal(strict=strict)[0]

def ios_target():   # as dmsh_build.py picks its targets: a Mac-only build (the NSP script's --platform mac / mac-app) compiles nothing for iOS
    return 'ios' in (os.environ.get('DMSH_TARGETS') or ('mac,ios' if os.environ.get('IOSOUT') else 'mac')).split(',')

def check_tools():
    bad, own = [], []
    for b in strict():
        m = OWN.fullmatch(b)
        if m: own.append((m[1], m[2], m[3]))   # (lock key, tested, actual)
        elif not (b.startswith('metal_iphoneos: ') and b.endswith(' / actual missing') and not ios_target()): bad.append(b)   # a Mac without the iOS platform
    if bad: return bad
    if own:
        below = [row for row in own if not meets_minimum(row[2])]
        if below and not allowed(): sys.exit(other_metal_message(below))
        print(untested_metal_note(own, override=bool(below and allowed())), flush=True)
    return []

if __name__ == '__main__':
    if sys.argv[1:] in (['--check-metal'], ['--check-metal', '--strict']):
        stop, note = inspect_metal(strict='--strict' in sys.argv[1:])
        if stop: print(stop); sys.exit(1)
        if note: print(note)
        sys.exit(0)
    tool_lock.check_tools = check_tools   # dmsh_build.py imports the same module object and calls it through the module
    sys.argv = [os.path.join(HERE, 'dmsh_build.py'), *sys.argv[1:]]
    runpy.run_path(sys.argv[0], run_name='__main__')
