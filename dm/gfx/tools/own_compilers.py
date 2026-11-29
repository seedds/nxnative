#!/usr/bin/env python3
# dmsh_build.py as a player's Mac runs it: the NSP script builds the shader libraries through this file. dmsh_build.py stops when any tool differs from dmsh_chain.lock;
# the translator (dmsh_xlate_bin), bundled SPIRV-Cross and Metal compilers (macOS and iOS) must match the lock. Issue #242 reported corruption with an untested Metal compiler;
# its role remains unconfirmed. Another Metal compiler stops the build with installation instructions unless DM_ALLOW_OTHER_METAL=1 (the NSP script's --allow-other-metal).
# The override reports the actual compiler, leaves the lock and chain version unchanged, and uses separate shader and variant cache entries keyed by that compiler and its SDK.
# A missing tool, another translator or another SPIRV-Cross always fails (a missing iOS compiler only when the build compiles for iOS). On the maintainer's Mac dmsh_build.py keeps the strict check. This wrapper is not part of the chain version.
# Usage: own_compilers.py <dmsh_build.py arguments>   (the environment as for dmsh_build.py)
#        own_compilers.py --check-metal              only the Metal compiler check: exit 1 with the message when it would stop the build (the NSP script runs it before its shader steps)
import collections, json, os, re, runpy, shutil, subprocess, sys, tempfile, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE); import dmsh_chain, tool_lock
OWN = re.compile(r'(metal_macosx|metal_iphoneos): lock (.*) / actual (?!missing$)(.*)')   # a missing compiler still stops the build
ALLOW = 'DM_ALLOW_OTHER_METAL'
XCODE_VERSION = '27.2'   # the Xcode whose Metal compiler dmsh_chain.lock records; README.md names it too
XCODE = f'Xcode {XCODE_VERSION} (macOS 26.6 or later)'
XCODE_APP = f'/Applications/Xcode-{XCODE_VERSION}.app'   # the name the message suggests for it beside a newer Xcode.app
strict = tool_lock.check_tools


class ShaderProgress:
    """The direct dmsh_build.py wrapper's console view of DMSH_PROGRESS, matching the NSP builder's Mac shaders line."""
    SPIN = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'
    BLOCKS = ' ▏▎▍▌▋▊▉'

    def __init__(self, path, stream=None, tty=None):
        self.path = path
        self.stream = stream or sys.stderr
        self.tty = self.stream.isatty() if tty is None else tty
        self.stop_event = threading.Event()
        self.thread = None
        self.shown = 0
        self.started = time.monotonic()
        self.step = None
        self.step_started = self.started
        self.hist = collections.deque()
        self.last_plain = 0.0
        self.last_state = None

    @staticmethod
    def hms(seconds):
        seconds = max(int(seconds), 0)
        if seconds < 60: return f'{seconds}s'
        minutes, seconds = divmod(seconds, 60)
        if minutes < 60: return f'{minutes}:{seconds:02d}'
        hours, minutes = divmod(minutes, 60)
        return f'{hours}:{minutes:02d}:{seconds:02d}'

    def format_line(self, payload, elapsed, eta, width=120, spin=None):
        step = payload.get('step') or 'compiling'
        done, total = payload.get('done'), payload.get('total')
        unit = payload.get('unit') or ('shaders' if step in ('cache check', 'compiling') else '')
        if step == 'cache check': note = f"{payload.get('cached', 0):,} cached"
        elif step == 'compiling': note = f"{payload.get('misses', 0):,} cache misses at start" if payload.get('misses') else ''
        elif payload.get('bytes'):
            size = payload['bytes']; note = f'{size / (2**30):.1f} GB' if size >= 2**30 else f'{size / (2**20):.1f} MB'
        else: note = payload.get('note') or ''
        count = '' if done is None else f'{done:,}' if not total else f'{done:,}/{total:,}'
        if count and unit: count += f' {unit}'
        frac = min(done / total, 0.99) if total and done is not None else None
        head = f'[1/1] Mac shaders · {step}'
        times = self.hms(elapsed) + (f' · ETA {self.hms(eta)}' if eta is not None else '')
        pct = f'{frac * 100:.0f}%' if frac is not None else ''
        spin = spin or self.SPIN[int(time.time() * 8) % len(self.SPIN)]
        for shown_note in (note, ''):
            rest = '  '.join(x for x in (' · '.join(x for x in (count, shown_note) if x), times) if x)
            barw = min(20, width - len(f'{spin} {head}  {pct:>4}  {rest}') - 3)
            if frac is None or barw >= 8: break
        if frac is not None and barw >= 8:
            cells = frac * barw; full = int(cells); part = int((cells - full) * 8)
            pct = ('█' * full + (self.BLOCKS[part] if part else '')).ljust(barw, '░') + f' {pct:>4}'
        return '  '.join(x for x in (f'{spin} {head}', pct, rest) if x)[:max(width - 1, 1)]

    def _read(self):
        try:
            with open(self.path) as f: return json.load(f)
        except (OSError, ValueError): return None

    def _eta(self, now, done, total):
        if done is None or not total: return None
        self.hist.append((now, done))
        while len(self.hist) > 2 and self.hist[1][0] < now - 60: self.hist.popleft()
        if len(self.hist) < 2: return None
        (t1, d1), (t2, d2) = self.hist[0], self.hist[-1]
        if t2 - t1 < 3 or d2 <= d1: return None
        return max(total - done, 0) * (t2 - t1) / (d2 - d1)

    def _show(self, payload):
        now = time.monotonic(); step = payload.get('step') or 'compiling'
        if step != self.step:
            self.step = step; self.step_started = now; self.hist.clear()
        eta = self._eta(now, payload.get('done'), payload.get('total'))
        width = shutil.get_terminal_size((120, 20)).columns
        line = self.format_line(payload, now - self.started, eta, width)
        state = (step, payload.get('done'), payload.get('total'), payload.get('cached'), payload.get('misses'), payload.get('bytes'), payload.get('note'))
        if self.tty:
            self.stream.write('\r' + line.ljust(self.shown)); self.stream.flush(); self.shown = len(line)
        elif state != self.last_state and (step != (self.last_state or (None,))[0] or now - self.last_plain >= 10 or payload.get('done') == payload.get('total')):
            print(line, file=self.stream, flush=True); self.last_plain = now
        self.last_state = state

    def _run(self):
        while not self.stop_event.wait(0.5):
            payload = self._read()
            if payload: self._show(payload)

    def start(self):
        if not self.path: return
        try: os.unlink(self.path)
        except FileNotFoundError: pass
        except OSError: pass
        self.thread = threading.Thread(target=self._run, name='dmsh-progress', daemon=True); self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread: self.thread.join(timeout=2)
        payload = self._read()
        if payload: self._show(payload)
        if self.tty and self.shown: self.stream.write('\n'); self.stream.flush(); self.shown = 0

def allowed(): return os.environ.get(ALLOW) == '1'

def metal_version(sdk):   # as tool_lock.tools_now records it: the first line of metal --version, 'missing' without one
    r = subprocess.run(['xcrun', '-sdk', sdk, 'metal', '--version'], capture_output=True, text=True)
    return (r.stdout.splitlines() or ['missing'])[0]

def selected_xcode():   # ' (selected: Xcode 27.3 in /Applications/Xcode.app/Contents/Developer)', '' when it cannot be read; both tools follow DEVELOPER_DIR as xcrun does
    try:
        dev = subprocess.run(['xcode-select', '-p'], capture_output=True, text=True).stdout.strip()
        ver = (subprocess.run(['xcodebuild', '-version'], capture_output=True, text=True).stdout.splitlines() or [''])[0]
    except OSError: return ''
    return f' (selected: {ver or "no Xcode"} in {dev})' if dev else ''

def other_metal_message(metal):
    """The stop message for the Metal compilers that differ from the lock: [(lock key, tested, actual)]. Each Xcode downloads and uses its own Metal toolchain (a system asset),
    whatever the macOS version, so with a newer Xcode selected -downloadComponent fetches that Xcode's compiler again: the tested Xcode must be selected first (GitHub issue #717)"""
    return ('[RED] this Mac\'s Metal compiler is not the one the shaders were tested with (dm/gfx/tools/dmsh_chain.lock): ' +
            '; '.join(f'{k} {now} (tested: {want})' for k, want, now in metal) +
            f'. Untested compilers are unsupported (GitHub issue #242). The Metal compiler is the selected Xcode\'s{selected_xcode()}: install {XCODE} '
            f'from https://developer.apple.com/download/all/ (beside a newer Xcode, as {XCODE_APP}), select it (sudo xcode-select -s {XCODE_APP}, '
            f'or DEVELOPER_DIR={XCODE_APP}/Contents/Developer for one build), then download its Metal toolchain (xcodebuild -downloadComponent MetalToolchain), '
            f'or set {ALLOW}=1 (the NSP script\'s --allow-other-metal) to build with this one anyway')

def other_metal():
    """The Metal compilers (macOS, iOS) that differ from the lock and are present: [(lock key, tested, actual)]; a missing one is dmsh_build.py's to report"""
    with open(dmsh_chain.LOCK) as f: want = dict(l.rstrip('\n').split('\t', 1) for l in f if '\t' in l and not l.startswith('#'))
    out = []
    for sdk in ('macosx', 'iphoneos'):
        now = metal_version(sdk)
        if now != 'missing' and now != want.get('metal_' + sdk): out.append(('metal_' + sdk, want.get('metal_' + sdk), now))
    return out

def check_metal():   # --check-metal: the stop message, '' when the build may go on
    metal = other_metal()
    return other_metal_message(metal) if metal and not allowed() else ''

def ios_target():   # as dmsh_build.py picks its targets: a Mac-only build (the NSP script's --platform mac / mac-app) compiles nothing for iOS
    return 'ios' in (os.environ.get('DMSH_TARGETS') or ('mac,ios' if os.environ.get('IOSOUT') else 'mac')).split(',')

def check_tools():
    bad, own = [], []
    for b in strict():
        m = OWN.fullmatch(b)
        if m: own.append((m[1], m[2], m[3]))   # (lock key, tested, actual)
        elif not (b.startswith('metal_iphoneos: ') and b.endswith(' / actual missing') and not ios_target()): bad.append(b)   # a Mac without the iOS platform
    if bad: return bad
    metal = own
    if metal and not allowed(): sys.exit(other_metal_message(metal))
    if own: print('note: built with this Mac\'s compilers, not the ones the shaders were tested with (dmsh_chain.lock): ' +
                  '; '.join(f'{k} {now} (tested: {want})' for k, want, now in own) + (f' ({ALLOW}=1)' if metal else ''), flush=True)
    return []

if __name__ == '__main__':
    if sys.argv[1:] == ['--check-metal']:
        msg = check_metal()
        if msg: print(msg)
        sys.exit(1 if msg else 0)
    tool_lock.check_tools = check_tools   # dmsh_build.py imports the same module object and calls it through the module
    sys.argv = [os.path.join(HERE, 'dmsh_build.py'), *sys.argv[1:]]
    progress_path = os.environ.get('DMSH_PROGRESS')
    own_progress = not progress_path
    if own_progress:
        progress_path = os.path.join(tempfile.gettempdir(), f'dmsh-progress-{os.getpid()}.json')
        os.environ['DMSH_PROGRESS'] = progress_path
    progress = ShaderProgress(progress_path); progress.start()
    try: runpy.run_path(sys.argv[0], run_name='__main__')
    finally:
        progress.stop()
        if own_progress:
            try: os.unlink(progress_path)
            except FileNotFoundError: pass
