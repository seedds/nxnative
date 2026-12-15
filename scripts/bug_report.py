#!/usr/bin/env python3
"""Collect what the bug report form asks for into one zip file to attach to an issue, and never any game data.

    python3 scripts/bug_report.py <title ID | path to the .app | NSP folder> [--ios-log FILE] [--out FILE]

The zip holds report.md (one section per field of the bug form, filled in where the script can know it) and the text files below.
ALLOWED is the whole list of what can go in; nothing else is read. Every text file is redacted (home folder -> ~, lines that look like key material dropped) and cut to a size cap.
Exit code: 0 done, 1 the file could not be written, 2 the target was not understood."""
import argparse
import datetime
import os
import plistlib
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHAIN_H = 'dm/gfx/nvn/dmsh_chain.h'
TOTAL_CAP = 20 * 1024 * 1024    # the zip's text content, before compression
FILE_CAP = 4 * 1024 * 1024      # one file: longer ones keep the first and last half of this
CRASH_MAX, CRASH_DAYS = 3, 7
GPU_EVENT_MAX = 10
COMPILER_MAX = 5                # Metal compiler crash reports: one run can leave dozens of the same fault
COMPILER_HEAD = 1 << 16         # bytes of a compiler crash report read for the process it compiled for (responsibleProc sits within its first 2 KB)
GPU_EVENT_MARGIN = 120          # seconds after a log's last line in which macOS may still write the run's report
HOST_BUILD_LOGS = frozenset({'pso_prebuild.log', 'pso_offline_mac.log', 'pso_prewarm_mac.log', 'nro_capture.log'})
SYSTEM_REPORTS = '/Library/Logs/DiagnosticReports'

# The allow-list: the only things this script reads into the bundle. Anything else (RomFS, NSO, NSP, NCA, .metallib, .metal, shader .json, saves, pso_*, screenshots, keys)
# is not on it, so it cannot get in by a new file type turning up.
ALLOWED = (
    '~/Library/Logs/nxnative/<title ID>.log and .prev.log (the Mac app\'s log)',
    '~/Library/Application Support/nxnative/<title ID>/env.txt (the player\'s settings file)',
    'Contents/Resources/dm/env.txt of the app (settings baked in with --env-file)',
    'the app\'s saved choices: launcher.* keys and dataFolder of its preferences domain',
    '<NSP folder>/<title ID>_build/logs/*.log and *.txt (the NSP script\'s step logs; regular text files directly in logs/, nothing else under the build folder)',
    'the file given with --ios-log (a text file other than .keys)',
    '~/Library/Logs/DiagnosticReports/ crash reports (.ips, .crash) of dmhost or the app, the newest 3 of the last 7 days',
    '/Library/Logs/DiagnosticReports/ and ~/Library/Logs/DiagnosticReports/ GPU fault reports (gpuEvent-<process>-*.ips) of dmhost or the app written during this game\'s last two Mac app runs (with no Mac app log, of the last 7 days, marked as not matched), the newest 10',
    '/Library/Logs/DiagnosticReports/ and ~/Library/Logs/DiagnosticReports/ Metal compiler crash reports (MTLCompilerService-*.ips) whose responsible process is dmhost or the app: those of this app\'s coalition, and of a host run another way during this game\'s last two Mac app runs or its build\'s host steps (with neither, of the last 7 days, marked as not matched), the newest 5',
    'Info.plist of the app (a few keys, or of a matching Mac .app directly in the NSP folder for its commit and shader chain stamps), game.tsv of the profile (name and build rows), dm/gfx/nvn/dmsh_chain.h, the names of the b-<V> folders in the app\'s ShaderLibraries bundle (or Contents/Resources/msl/) or the build\'s shader/, shader/cache/ and shader/ios/',
)

HEX = r'[0-9a-fA-F]'
# "key" (title_key, master_key_00, prod.keys line "aes_kek_generation_source = ...") followed by only separators and then 32 or more hex characters
KEY_LINE = re.compile(rf'(?i)key\w*[\s=:"\'\[\],]*{HEX}{{32,}}')
KEY_LINE2 = re.compile(rf'(?i)(?:title|master|prod|common|aes|kek|rights)[\w ]*[=:]\s*"?{HEX}{{32,}}\b')   # "titlekek_source = <hex>" and the like
SECRET_NAME = re.compile(r'(?i)(key|secret|token|password)')
BUILD_LINE = re.compile(r'^\[dm\] build: commit ([^,\r\n]+), shader chain ([0-9a-fA-F]+)(?:, profile ([0-9a-fA-F]{16}))?\s*$', re.M)
MODS_LINE = re.compile(r'^\[dm\] (?:\[RED\] )?mods: .*$', re.M)   # the host's start-up list of the run's mods (dm/host/hle_mods.c)


def redact(text, home):
    """text with the home folder written as ~ and the lines that look like key material dropped; (text, number of dropped lines)"""
    homes = {h for h in (home, os.path.realpath(home)) if h and h != '/'}
    out, dropped = [], 0
    for line in text.splitlines(keepends=True):
        if KEY_LINE.search(line) or KEY_LINE2.search(line):
            dropped += 1; continue
        for h in sorted(homes, key=len, reverse=True): line = line.replace(h, '~')
        out.append(line)
    if dropped: out.append(f'[bug_report: {dropped} line(s) that look like key material were removed]\n')
    return ''.join(out), dropped


def cut(text, cap):
    """Text of at most cap UTF-8 bytes, including the truncation marker."""
    b = text.encode('utf-8', 'replace')
    if len(b) <= cap: return text, False
    mid = b'\n[bug_report: bytes cut here; the first and last parts are kept]\n'
    if cap <= len(mid): return mid[:cap].decode('utf-8'), True
    h = (cap - len(mid)) // 2
    return b[:h].decode('utf-8', 'ignore') + mid.decode('utf-8') + (b[-h:].decode('utf-8', 'ignore') if h else ''), True


def read_text(path):
    """A regular text file's content (over FILE_CAP: complete lines at both ends), or None (a .keys file, a symlink, nonregular or binary)."""
    p = Path(path)
    if p.suffix.lower() == '.keys' or p.is_symlink() or not p.is_file(): return None
    with open(p, 'rb') as f:
        if b'\0' in f.read(4096): return None
        f.seek(0, 2); size = f.tell(); f.seek(0)
        if size <= FILE_CAP: return f.read().decode('utf-8', 'replace')
        a = f.read(FILE_CAP // 2)
        f.seek(size - FILE_CAP // 2 - 1); before = f.read(1); b = f.read()
        # Redaction matches whole lines. A cut can detach a key's value from its
        # name or leave fewer than 32 hex digits, making the fragment look safe.
        a = a[:a.rfind(b'\n') + 1]
        if before != b'\n': b = b.partition(b'\n')[2]
        return a.decode('utf-8', 'replace') + f'\n[bug_report: {size - len(a) - len(b)} bytes cut here]\n' + b.decode('utf-8', 'replace')


def run_out(cmd, timeout=20):
    try: r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError): return ''
    return r.stdout.strip() if r.returncode == 0 else ''


def read_prefs(bundle_id):
    """the app's saved choices (launcher.* and dataFolder only) from its preferences domain; {} when it has none or defaults is missing"""
    try: r = subprocess.run(['defaults', 'export', bundle_id, '-'], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError): return {}
    if r.returncode: return {}
    try: d = plistlib.loads(r.stdout)
    except Exception: return {}
    return {k: v for k, v in sorted(d.items()) if k.startswith('launcher.') or k == 'dataFolder'}


def app_title_id(app):
    """the DMTitleID of a Mac app the NSP script packed, or None"""
    try: plist = plistlib.loads((app / 'Contents/Info.plist').read_bytes())
    except Exception: return None
    tid = str(plist.get('DMTitleID', '')).upper()
    return tid if re.fullmatch(r'[0-9A-F]{16}', tid) else None


def nsp_apps(nsp, tid):
    """the Mac apps directly in the NSP folder (where the NSP script writes one) that carry this title ID"""
    try: entries = list(nsp.iterdir())
    except OSError: return []
    return sorted(d for d in entries if d.suffix == '.app' and d.is_dir() and not d.is_symlink() and app_title_id(d) == tid)


def resolve(target, base=None):
    """the target as {title_id, app, nsp, build, nsp_apps}; None when it is none of a title ID, an .app or an NSP folder.
    nsp_apps (an NSP folder only): its Mac apps of the title, whose stamps the report takes when there is exactly one."""
    t: dict = {'title_id': None, 'app': None, 'nsp': None, 'build': None, 'nsp_apps': None}
    if re.fullmatch(r'(?i)[0-9a-f]{16}', target):
        t['title_id'] = target.upper(); return t
    p = Path(target).expanduser()
    if p.is_dir() and p.suffix == '.app':
        tid = app_title_id(p)
        if not tid: return None
        t.update(title_id=tid, app=p); return t
    if p.is_dir():
        builds = sorted(d for d in p.iterdir() if d.is_dir() and re.fullmatch(r'(?i)[0-9a-f]{16}_build', d.name))
        if p.name.endswith('_build') and re.fullmatch(r'(?i)[0-9a-f]{16}_build', p.name): builds, p = [p], p.parent
        if len(builds) != 1: return None
        tid = builds[0].name[:16].upper()
        t.update(title_id=tid, nsp=p, build=builds[0], nsp_apps=nsp_apps(p, tid)); return t
    return None


def tsv_rows(path):
    try: lines = Path(path).read_text(errors='replace').splitlines()
    except OSError: return []
    return [l.split('\t') for l in lines if l and not l.startswith('#')]


def profile_info(tid, build):
    """(name, [(version, display version)]) from the profile's game.tsv: the repository's, else the NSP script's provisional one"""
    for g in (REPO / 'dm/games' / tid / 'game.tsv', *( [build / 'profile' / tid / 'game.tsv'] if build else [])):
        rows = tsv_rows(g)
        if rows:
            name = next((r[1] for r in rows if r[0] == 'name' and len(r) > 1), None)
            return name, [(r[1], r[2]) for r in rows if r[0] == 'build' and len(r) > 2]
    return None, []


def chain_version():
    try: m = re.search(r'#define DMSH_CHAIN "(.*)"', (REPO / CHAIN_H).read_text())
    except OSError: return None
    return m.group(1) if m else None


def shader_dirs(app, build):
    """Available library names only (a folder b-<chain>/ or its image b-<chain>.img, which dmsh_build.py writes); a build may retain several old chains, so none establishes the chain the player ran."""
    root = app if app else build
    app_root = app.resolve() if app else None
    if app:
        bundle_msl = app / 'Contents/PlugIns/ShaderLibraries.bundle/Contents/Resources/msl'
        dirs = [bundle_msl, app / 'Contents/Resources/msl']
    else:
        dirs = [build / s for s in ('shader', 'shader/cache', 'shader/ios')] if build else []
    found = []
    for d in dirs:
        if app_root:
            # Stay inside the app bundle (older packed Mac apps linked Contents/Resources/msl into ShaderLibraries.bundle).
            try:
                if not d.resolve().is_relative_to(app_root): continue
            except OSError: continue
        if not d.is_dir(): continue
        found.extend(p.relative_to(root).as_posix() for p in d.iterdir()
                     if not p.is_symlink() and ((p.is_dir() and re.fullmatch(r'b-[0-9a-f]+', p.name)) or (p.is_file() and re.fullmatch(r'b-[0-9a-f]+\.img', p.name))))
        if app and found: break
    return sorted(found)


def git_state():
    c = run_out(['git', '-C', str(REPO), 'rev-parse', '--short', 'HEAD'])
    if not c: return None
    return c + (' (modified)' if run_out(['git', '-C', str(REPO), 'status', '--porcelain', '--untracked-files=no']) else '')


def device():
    d = {'Mac': run_out(['sysctl', '-n', 'hw.model']), 'Chip': run_out(['sysctl', '-n', 'machdep.cpu.brand_string']),
         'macOS': run_out(['sw_vers', '-productVersion']), 'Xcode': ' '.join(run_out(['xcodebuild', '-version']).split('\n')[:2]),
         'Metal compiler': (run_out(['xcrun', '-sdk', 'macosx', 'metal', '--version']).split('\n') or [''])[0]}
    return {k: v or 'unknown' for k, v in d.items()}


class Bundle:
    def __init__(self, home, total_cap=TOTAL_CAP, file_cap=FILE_CAP):
        self.home, self.total_cap, self.file_cap = home, total_cap, file_cap
        self.files, self.notes, self.used = {}, [], 0

    def add(self, arc, text, what):
        """add a text file: redacted, cut to the file cap, and refused when the total cap would be passed"""
        text, dropped = redact(text, self.home)
        text, was_cut = cut(text, self.file_cap)
        n = len(text.encode('utf-8', 'replace'))
        if self.used + n > self.total_cap:
            self.notes.append(f'{what}: left out, the 20 MB cap of the bundle is reached'); return
        self.used += n; self.files[arc] = text
        extra = ([f'{dropped} key-like line(s) removed'] if dropped else []) + (['cut to the first and last part'] if was_cut else [])
        self.notes.append(f'{what}: included ({n // 1024} KiB){"; " + "; ".join(extra) if extra else ""}')

    def add_file(self, arc, path, what):
        t = read_text(path) if Path(path).exists() else None
        if t is None: self.notes.append(f'{what}: not found or not a text file ({self.short(path)})')
        else: self.add(arc, t, what)

    def short(self, p): return redact(str(p), self.home)[0]


def crash_reports(home, names, now=None):
    d = Path(home) / 'Library/Logs/DiagnosticReports'
    now = now or datetime.datetime.now().timestamp()
    try: items = [p for p in d.iterdir() if p.suffix in ('.ips', '.crash') and any(p.name.startswith(n) for n in names) and p.is_file() and not p.is_symlink()]
    except OSError: return []
    items = [p for p in items if now - p.stat().st_mtime <= CRASH_DAYS * 86400]
    return sorted(items, key=lambda p: p.stat().st_mtime, reverse=True)[:CRASH_MAX]


def _log_window(path):
    try: st = path.lstat()
    except OSError: return None
    if not stat.S_ISREG(st.st_mode): return None
    return (min(getattr(st, 'st_birthtime', st.st_mtime), st.st_mtime), st.st_mtime + GPU_EVENT_MARGIN)


def run_windows(home, tid):
    """(start, end) of this title's last two Mac app runs, from the two logs the launcher keeps: it starts a new file at each start. Every packed app's process is called nxnative and its host dmhost,
    so a report's name does not say which game it is of, and its time is what tells them apart"""
    out = []
    for name in (f'{tid}.log', f'{tid}.prev.log'):
        w = _log_window(Path(home) / 'Library/Logs/nxnative' / name)
        if w: out.append(w)
    return out


def build_windows(build):
    """(start, end) of the NSP script's host-running step logs in build/logs (pso_prebuild.log, pso_offline_mac.log, legacy pso_prewarm_mac.log, nro_capture.log),
    which invoke dmhost outside any Mac app run; non-host steps such as dmsh_build.log are excluded so parallel title builds do not cross-attribute Terminal runs"""
    out = []
    if not build: return out
    ld = Path(build) / 'logs'
    for name in sorted(HOST_BUILD_LOGS):
        w = _log_window(ld / name)
        if w: out.append(w)
    return out


def gpu_event_reports(home, names, system=None, now=None, windows=()):
    """the reports macOS writes for a GPU hang or page fault of the host (gpuEvent-<process, 16 characters>-*.ips), from the system's folder and the user's, of the last CRASH_DAYS days: with windows, only those
    written during one of them. Returns (the newest GPU_EVENT_MAX, how many others of these processes the windows left out)"""
    now = datetime.datetime.now().timestamp() if now is None else now
    system = SYSTEM_REPORTS if system is None else system
    pre = tuple(dict.fromkeys(f'gpuEvent-{n[:16]}-' for n in names if n))
    if not pre: return [], 0
    by_name = {}
    for d in (Path(system), Path(home) / 'Library/Logs/DiagnosticReports'):
        try: entries = list(d.iterdir())
        except OSError: continue
        for p in entries:
            if p.suffix != '.ips' or not p.name.startswith(pre): continue
            try: st = p.lstat()
            except OSError: continue
            if not stat.S_ISREG(st.st_mode) or now - st.st_mtime > CRASH_DAYS * 86400: continue
            prev = by_name.get(p.name)
            if prev is None or st.st_mtime > prev[0]: by_name[p.name] = (st.st_mtime, p)
    items = list(by_name.values())
    kept = [(mt, p) for mt, p in items if any(a <= mt <= b for a, b in windows)] if windows else items
    kept.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in kept[:GPU_EVENT_MAX]], len(items) - len(kept)


RESPONSIBLE = re.compile(r'"responsibleProc"\s*:\s*"([^"]*)"')
COALITION = re.compile(r'"coalitionName"\s*:\s*"([^"]*)"')


def compiler_reports(home, names, system=None, now=None, windows=(), bundle_id=None):
    """the reports macOS writes when its Metal compiler service crashes compiling for the host (MTLCompilerService-*.ips, from the system's folder and the user's, of the last
    CRASH_DAYS days). The service is a process of its own, so its report is named after it; the body's responsibleProc names the process it compiled for and coalitionName the
    app that launched it. A report whose coalition is this app (bundle_id) is this game's; one of another packed app (org.nxnative.*) is not; one of the host run another way (a
    terminal's coalition) counts when written during one of windows, or with no windows at all, of the last CRASH_DAYS days, not matched.
    Returns ([(path, matched)] the newest COMPILER_MAX, how many the windows left out, how many past the cap)"""
    now = datetime.datetime.now().timestamp() if now is None else now
    system = SYSTEM_REPORTS if system is None else system
    want = {n for n in names if n}
    if not want: return [], 0, 0
    mine = (bundle_id or '').lower()
    by_name = {}
    for d in (Path(system), Path(home) / 'Library/Logs/DiagnosticReports'):
        try: entries = list(d.iterdir())
        except OSError: continue
        for p in entries:
            if p.suffix != '.ips' or not p.name.startswith('MTLCompilerService-'): continue
            try: st = p.lstat()
            except OSError: continue
            if not stat.S_ISREG(st.st_mode) or now - st.st_mtime > CRASH_DAYS * 86400: continue
            try:
                with open(p, 'rb') as f: head = f.read(COMPILER_HEAD).decode('utf-8', 'replace')
            except OSError: continue
            m, c = RESPONSIBLE.search(head), COALITION.search(head)
            if not m or m.group(1) not in want: continue   # another process's compile (Xcode, a browser)
            coal = c.group(1).lower() if c else ''
            if coal.startswith('org.nxnative.') and coal != mine: continue   # another packed game's host
            prev = by_name.get(p.name)
            if prev is None or st.st_mtime > prev[0]: by_name[p.name] = (st.st_mtime, p, bool(mine) and coal == mine)
    items = list(by_name.values())
    if windows: kept = [(mt, p, True) for mt, p, own in items if own or any(a <= mt <= b for a, b in windows)]
    else: kept = [(mt, p, own) for mt, p, own in items]
    kept.sort(key=lambda x: x[0], reverse=True)
    return [(p, ok) for _, p, ok in kept[:COMPILER_MAX]], len(items) - len(kept), max(0, len(kept) - COMPILER_MAX)


def log_provenance(text):
    """(commit, chain) from the last host startup line ("[dm] build: commit …, shader chain …") in a collected log, or (None, None)"""
    if not text: return None, None
    matches = list(BUILD_LINE.finditer(text))
    if not matches: return None, None
    c = matches[-1].group(1).strip()
    commit = None if not c or c.lower() in ('not recorded', 'unknown') else c
    return commit, matches[-1].group(2)


def log_mods(text):
    """The "mods:" lines of the last host start in a collected log (after its "build:" line), or None when that start logged none (a host from before the list)"""
    if not text: return None
    starts = list(BUILD_LINE.finditer(text))
    lines = [m.group(0).rstrip() for m in MODS_LINE.finditer(text, starts[-1].end() if starts else 0)]
    return lines or None


def info_plist(app, b):
    try: return plistlib.loads((app / 'Contents/Info.plist').read_bytes())
    except Exception: b.notes.append(f'Info.plist of {app.name}: cannot be read'); return {}


def app_beside_note(tid, apps):
    if len(apps) == 1: return f'Mac app in the NSP folder: {apps[0].name} (fallback for commit and shader chain)'
    if not apps: return f'Mac app in the NSP folder: none with title ID {tid}; commit and shader chain not recorded there'
    return f'Mac app in the NSP folder: {len(apps)} with title ID {tid} ({", ".join(a.name for a in apps)}); commit and shader chain not guessed from them'


def collect(target, ios_log=None, home=None, total_cap=TOTAL_CAP, file_cap=FILE_CAP, system_reports=None):
    """the bundle for target: (Bundle, report.md text)"""
    home = home or str(Path.home())
    b = Bundle(home, total_cap, file_cap)
    # report.md contains settings and preferences too. Reserve its maximum size before admitting logs, then account for its actual bytes below.
    report_cap = min(file_cap, total_cap)
    b.used = report_cap
    tid, app, build, beside = target['title_id'], target['app'], target['build'], target.get('nsp_apps')
    if beside is not None and not ios_log: b.notes.append(app_beside_note(tid, beside))
    # An NSP folder's one app of the title gives only fallback stamps (never for --ios-log): a build in that folder can be run without it, so its name, version and settings stay out.
    stamped = app if app else (beside[0] if beside and len(beside) == 1 and not ios_log else None)
    plist = info_plist(app, b) if app else {}
    stamps = info_plist(stamped, b) if stamped and stamped != app else plist
    bundle_id = plist.get('CFBundleIdentifier') or f'org.nxnative.{tid.lower()}'
    pname, builds = profile_info(tid, build)
    name = plist.get('CFBundleDisplayName') or plist.get('CFBundleName') or pname or 'unknown'
    version = plist.get('CFBundleShortVersionString') or plist.get('CFBundleVersion')
    vtxt = version or (', '.join(f'{dv} ({v})' for v, dv in builds) + ' (the profile\'s builds; the one you packed is not recorded)' if builds else 'unknown')

    # logs
    lg = Path(home) / 'Library/Logs/nxnative'
    b.add_file(f'logs/mac-app/{tid}.log', lg / f'{tid}.log', 'Mac app log')
    b.add_file(f'logs/mac-app/{tid}.prev.log', lg / f'{tid}.prev.log', 'Mac app previous log')
    env = Path(home) / 'Library/Application Support/nxnative' / tid / 'env.txt'
    env_text = read_text(env) if env.exists() else None
    bundled_env = read_text(app / 'Contents/Resources/dm/env.txt') if app else None
    ios_arc = 'logs/ios/' + (Path(ios_log).name or 'log.txt') if ios_log else None
    if ios_arc: b.add_file(ios_arc, ios_log, 'iPhone log (--ios-log)')
    if build:
        ld = build / 'logs'
        names = sorted(p.name for p in ld.iterdir() if p.suffix in ('.log', '.txt') and p.is_file() and not p.is_symlink()) if ld.is_dir() else []
        if not names: b.notes.append(f'NSP script logs: none found in {b.short(ld)}')
        for n in names: b.add_file(f'logs/build/{n}', ld / n, f'build log {n}')
    else:
        b.notes.append('NSP script logs: skipped, no NSP folder given')
    exe = [e for e in (plist.get('CFBundleExecutable'), 'dmhost') if e]
    cr = crash_reports(home, exe)
    if not cr: b.notes.append('Crash reports of dmhost or the app itself: none in the last 7 days')
    for p in cr: b.add_file(f'crash/{p.name}', p, f'crash report {p.name}')
    windows = run_windows(home, tid)
    gpu, other = gpu_event_reports(home, exe, system_reports, windows=windows)
    for p in gpu: b.add_file(f'crash/{p.name}', p, f'GPU fault report {p.name}' + ('' if windows else ' (not matched to this game: it has no Mac app log)'))
    if other: b.notes.append(f"GPU fault reports: {other} from outside this game's last two Mac app runs left out")
    comp_windows = windows + build_windows(build)
    comp, other, more = compiler_reports(home, exe, system_reports, windows=comp_windows, bundle_id=bundle_id)
    for p, ok in comp: b.add_file(f'crash/{p.name}', p, f'Metal compiler crash report {p.name}' + ('' if ok else ' (not matched to this game: it has no Mac app or build log)'))
    if other: b.notes.append(f"Metal compiler crash reports: {other} from outside this game's last two Mac app runs and its build left out")
    if more:
        scope = 'of these runs' if comp_windows else f'from the last {CRASH_DAYS} days'
        b.notes.append(f'Metal compiler crash reports: {more} more {scope} left out (the newest {COMPILER_MAX} taken)')

    # settings
    prefs = read_prefs(bundle_id)
    pl = [f'{k} = {v}' for k, v in prefs.items()]
    dm_env = [f'{k}={v}' for k, v in sorted(os.environ.items()) if k.startswith('DM_') and not SECRET_NAME.search(k)]
    log_arc = ios_arc if ios_arc else (f'logs/mac-app/{tid}.log' if f'logs/mac-app/{tid}.log' in b.files else f'logs/mac-app/{tid}.prev.log' if f'logs/mac-app/{tid}.prev.log' in b.files else None)
    log_commit, log_chain = (None, None) if app else log_provenance(b.files.get(log_arc) if log_arc else None)
    mods = log_mods(b.files.get(log_arc)) if log_arc else None
    has_log_stamp = bool(log_commit or log_chain)
    bdirs = shader_dirs(stamped, build)
    source = 'iPhone log' if ios_arc and not app else 'app' if stamped else 'build' if build else 'target'
    # Prefer the run log's startup stamp over a sibling app in the NSP folder (which may be stale or absent). An app beside the build is named with its stamps.
    app_origin = f' (recorded by {stamped.name} in the NSP folder)' if stamped and stamped != app else ''
    log_origin = f' (logged by {log_arc})' if log_arc else ''
    app_commit = stamps.get('DMCommit')
    # The collector's checkout need not be the checkout that built this app. A packaged app's sole b-<V> library is its actual chain.
    app_chain = stamps.get('DMChain') or (Path(bdirs[0]).name.removeprefix('b-').removesuffix('.img') if stamped and len(bdirs) == 1 else None)
    commit = (f'{log_commit}{log_origin}' if log_commit else f'unknown (not recorded by {log_arc})') if has_log_stamp else (f'{app_commit}{app_origin}' if app_commit else f'unknown (not recorded by the {source})')
    chain_val = (f'{log_chain}{log_origin}' if log_chain else None) if has_log_stamp else (f'{app_chain}{app_origin}' if app_chain else None)
    chain_text = chain_val or f'unknown (not recorded by the {source})'
    listed = bdirs + (shader_dirs(None, build) if stamped and build else [])   # the app's libraries, then the build's
    if listed: chain_text += '\n\nAvailable shader folder(s): ' + ', '.join(listed)
    collector = f'Collector checkout: {git_state() or "unknown"}; shader chain: {chain_version() or "unknown"} (collector only; does not identify the build that ran).'
    dev = device()

    def block(lines): return '```\n' + '\n'.join(lines) + '\n```' if lines else 'none'
    mods_text = (['Mods in the run (its "mods:" lines, logged by ' + log_arc + '):', block(mods)] if mods else
                 [f'Mods in the run: not recorded by {log_arc} (a host from before its "mods:" lines, or a run that ended before them)' if log_arc else 'Mods in the run: no run log collected'])
    kind = 'Mac app (--platform mac-app)' if app else None
    r = ['# nxnative bug report data', '',
         f'Made by scripts/bug_report.py on {datetime.date.today().isoformat()}. Paste the sections into the bug form; attach this file.', '',
         '## Game, title ID and version', f'{name}, {tid}, {vtxt}', '',
         '## nxnative commit', commit, '',
         '## Shader chain version', chain_text, '', collector, '',
         '## How it was built and run', kind or 'fill in', '',
         '## Device and OS'] + [f'{k}: {v}' for k, v in dev.items()] + ['', '## Settings and environment overrides',
         'Player env.txt (Application Support):', block(env_text.splitlines() if env_text else []),
         'Bundled env.txt (Contents/Resources/dm/env.txt):', block(bundled_env.splitlines() if bundled_env else []),
         'Saved choices:', block(pl), 'DM_* in the terminal this script ran in:', block(dm_env)] + mods_text + ['',
         '## Logs and files included'] + [f'- {n}' for n in b.notes] + ['', 'Nothing here contains game files or keys.', '']
    text = '\n'.join(r)
    # env.txt and report.md go through the same redaction as the files
    text, _ = redact(text, home)
    text, _ = cut(text, report_cap)
    b.used += len(text.encode('utf-8')) - report_cap
    return b, text


def write_zip(out, b, report):
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('report.md', report)
        for arc, t in b.files.items(): z.writestr(arc, t)


def main(argv=None):
    ap = argparse.ArgumentParser(description='Collect logs, versions and settings into one zip to attach to a bug report. Never includes game files or keys.')
    ap.add_argument('target', help='title ID (16 hex digits), path to the .app, or the NSP folder (or its <title ID>_build folder)')
    ap.add_argument('--ios-log', metavar='FILE', help='log.txt from the iPhone or iPad (Files app)')
    ap.add_argument('--out', metavar='FILE', help='output zip (default nxnative-report-<title ID>-<date>.zip here)')
    a = ap.parse_args(argv)
    t = resolve(a.target)
    if not t:
        print('bug_report: the target is not a title ID, a Mac .app made by the NSP script, or an NSP folder with one <title ID>_build folder', file=sys.stderr); return 2
    b, report = collect(t, a.ios_log)
    out = Path(a.out) if a.out else Path(f'nxnative-report-{t["title_id"]}-{datetime.date.today().isoformat()}.zip')
    try: write_zip(out, b, report)
    except OSError as e:
        print(f'bug_report: cannot write {out}: {e}', file=sys.stderr); return 1
    print('Included:\n' + '\n'.join(f'  {n}' for n in b.notes))
    print(f'\n{out.resolve()} ({out.stat().st_size / 1024:.0f} KiB)')
    print('Attach this file to the bug report; it contains no game files')
    return 0


if __name__ == '__main__':
    sys.exit(main())
