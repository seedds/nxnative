#!/usr/bin/env python3
# The translation chain's tools against their lock file dm/gfx/tools/dmsh_chain.lock: the translator (its native executable, which holds Ryujinx's shader library, and the source digest it embeds), SPIRV-Cross and the Metal compilers (macOS / iOS).
# The lock is part of the chain version (dmsh_chain.py); these checks are not: they decide no shader's output, so a fix to a check or its message neither changes V nor the shaders' cache keys
# (dmsh_build.py CODE_FP). dmsh_build.py runs check_tools before it builds anything; own_compilers.py replaces it for a player's Mac.
# Usage: tool_lock.py --check-tools   verify that the actual tools match the lock file; on mismatch print [RED] lines and exit 1
#        tool_lock.py --update-lock   rewrite the lock file from the actual tools (run after rebuilding the translator (dm/tools/native_tools.sh) or spirv-cross, or changing Xcode, then dmsh_chain.py --header; both are committed)
import os, sys, hashlib, subprocess, shutil
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dmsh_chain import LOCK, XLATE_DIR, SPIRV_CROSS, xlate_source_sha

def sha16(p): return hashlib.sha256(open(p, 'rb').read()).hexdigest()[:16]

def tools_now(check_metal=True):
    """Actual tool fingerprints: the translator (a native executable that holds the Ryujinx shader library), spirv-cross, metal compiler (macOS / iOS)"""
    xl = os.path.join(XLATE_DIR, 'dmsh_xlate')
    t: dict = {'dmsh_xlate': sha16(xl) if os.path.isfile(xl) else 'missing'}
    t['xlate_source'] = xlate_embedded()
    sc = shutil.which(SPIRV_CROSS)
    t['spirv-cross'] = sha16(sc) if sc else 'missing'
    for sdk in ('macosx', 'iphoneos') if check_metal else ():
        r = subprocess.run(['xcrun', '-sdk', sdk, 'metal', '--version'], capture_output=True, text=True)
        if r.returncode != 0 or not r.stdout:
            # A prior sandboxed xcrun call can poison $TMPDIR/xcrun_db with a negative cryptexd MetalToolchain entry.
            r = subprocess.run(['xcrun', '--kill-cache', '-sdk', sdk, 'metal', '--version'], capture_output=True, text=True)
        t['metal_' + sdk] = (r.stdout.splitlines() or ['missing'])[0]
    return t

NO_RUN = 'does not run'
FIRST_START_S = 300   # macOS Gatekeeper / XProtect first-launch scanning on a freshly copied native executable can exceed 60 s before execve returns
def xlate_embedded():
    """The source digest the translator embeds (dmsh_xlate --source-sha), or 'does not run (<its first error line>)', so a translator that cannot start (missing, not executable, a download
    quarantined by macOS) is named as such rather than read as an empty digest and a stale translator"""
    try: r = subprocess.run([os.path.join(XLATE_DIR, 'dmsh_xlate'), '--source-sha'], capture_output=True, text=True, errors='replace', timeout=FIRST_START_S)
    except (OSError, subprocess.SubprocessError) as e: return f'{NO_RUN} ({e})'
    if r.returncode == 0 and r.stdout.strip(): return r.stdout.strip()
    return '%s (%s)' % (NO_RUN, (r.stderr.strip().splitlines() or r.stdout.strip().splitlines() or [f'exit code {r.returncode}'])[0])

def no_run_message(embedded): return f'the translator {embedded}: {os.path.join(XLATE_DIR, "dmsh_xlate")} is the committed native executable (dm/tools/native_tools.sh builds it); check out the repository again if it is missing or damaged'

def check_tools(check_metal=True):
    want = dict(l.rstrip('\n').split('\t', 1) for l in open(LOCK) if '\t' in l and not l.startswith('#'))
    now = tools_now() if check_metal else tools_now(False)
    ran = not now['xlate_source'].startswith(NO_RUN)
    bad = [f'{k}: lock {want.get(k)} / actual {v}' for k, v in now.items() if want.get(k) != v and (ran or k != 'xlate_source')]
    if not ran: bad.append(no_run_message(now['xlate_source']))
    elif now['xlate_source'] != xlate_source_sha(): bad.append(f'the translator was not built from the in-repo source: embedded source {now["xlate_source"]} / in repo {xlate_source_sha()} (rebuild it: dm/tools/native_tools.sh dmsh_xlate)')
    return bad

def update_lock(path=LOCK):
    t = tools_now()
    if t['xlate_source'].startswith(NO_RUN): sys.exit('[RED] ' + no_run_message(t['xlate_source']))
    if t['xlate_source'] != xlate_source_sha(): sys.exit(f'[RED] the translator was not built from the in-repo source (embedded {t["xlate_source"]} / in repo {xlate_source_sha()}): rebuild it first (dm/tools/native_tools.sh dmsh_xlate)')
    missing = [k for k, v in t.items() if v == 'missing']
    if missing: sys.exit(f'[RED] cannot update {path}: missing tools: {", ".join(missing)} (install/select the tested Xcode and run xcodebuild -downloadComponent MetalToolchain)')
    with open(path, 'w') as f:
        f.write('# Translation chain tool fingerprints (written by tool_lock.py --update-lock; regenerate after changing tools and commit it)\n' + ''.join(f'{k}\t{v}\n' for k, v in t.items()))
    print('wrote', path)

if __name__ == '__main__':
    a = sys.argv[1:]
    if a == ['--update-lock']:
        update_lock()
    elif a == ['--check-tools']:
        bad = check_tools()
        for b in bad: print('[RED] translation chain tools do not match the lock file: ' + b)
        sys.exit(1 if bad else 0)
    else: sys.exit('usage: tool_lock.py --check-tools | --update-lock')
