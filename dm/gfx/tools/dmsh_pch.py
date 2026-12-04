#!/usr/bin/env python3
# A precompiled header for the shader libraries' Metal compiles (dmsh_build.py mac_compile, ios_metal.compile). Each compile is a new metal process, and most of its front end was instantiating
# Metal's texture classes again: about 90 ms for each of the argument buffer's texture types and for its memory_coherence_device copy, 80% of a typical shader's front end (GitHub issue #1036).
# The module cache holds those templates, not their instantiations; this header holds the instantiations, so a compile reads them instead of making them.
# The translated source stays as it was: the header only adds the two includes the sources start with and completes classes, and declares no name. A class left out of CLASSES costs only its
# time. The output is byte-identical (checked on a shader of every kind in make(), so a compiler that behaves otherwise builds without the header), so -include-pch is not in the compile records
# (dmsh_build.py MAC_RECORD, ios_metal.RECORD), and like dmsh_mtlcache.py this file is not part of the chain version: it never changes the code in an output, it only makes one faster and keeps the source's name out of it (_run).
# One header per compile convention, made at the first compile of a process (about 2 s) and removed when it ends. Environment: DMSH_PCH=0 compiles without it.
import atexit, collections, concurrent.futures, os, shutil, subprocess, sys, tempfile, threading
from typing import cast

SAMPLED = ('texture2d', 'texture2d_array', 'texture3d', 'texturecube', 'texturecube_array', 'depth2d', 'depth2d_array', 'depthcube', 'depthcube_array')
WRITTEN = ('texture2d', 'texture2d_array', 'texture3d')
CLASSES = ([f'metal::{k}<float, metal::access::sample, metal::memory_coherence_{c}>' for k in SAMPLED for c in ('threadgroup', 'device')] +
           [f'metal::{k}<float, metal::access::write, metal::memory_coherence_threadgroup>' for k in WRITTEN])   # what shaders of eight games instantiated (-ftime-trace): float, sampled or written
HEADER = '#include <metal_stdlib>\n#include <simd/simd.h>\n' + ''.join(f'static_assert(sizeof({c}) > 0);\n' for c in CLASSES)
PROBE = '''#include <metal_stdlib>
#include <simd/simd.h>
using namespace metal;
struct set0 { texture2d<float> a [[id(0)]]; texture2d_array<float> b [[id(1)]]; texture3d<float> c [[id(2)]]; texturecube<float> d [[id(3)]]; depth2d_array<float> e [[id(4)]]; sampler s [[id(5)]]; };
struct main0_in { float4 uv [[user(locn0)]]; };
fragment float4 main0(main0_in in [[stage_in]], constant set0& t [[buffer(0)]])
{
    return t.a.sample(t.s, in.uv.xy) + t.b.sample(t.s, in.uv.xy, 0u) + t.c.sample(t.s, in.uv.xyz) + t.d.sample(t.s, in.uv.xyz) + t.e.sample(t.s, in.uv.xy, 0u);
}
'''
_lock, _headers = threading.Lock(), {}
_spawn_lock = threading.Lock()
if hasattr(os, 'register_at_fork'):
    def _reset_spawn_lock():
        global _spawn_lock
        _spawn_lock = threading.Lock()
    os.register_at_fork(after_in_child=_reset_spawn_lock)


def spawn_run(args, *, input=None, capture_output=False, timeout=None, check=False, **kwargs):
    """Run a child process with posix_spawn on macOS (close_fds=False) without leaking pipes across threads.
    CPython falls back to fork_exec on macOS whenever close_fds=True (_HAVE_POSIX_SPAWN_CLOSEFROM is False).
    Because macOS lacks pipe2(), os.pipe() creates fds briefly before setting FD_CLOEXEC; holding _spawn_lock
    only around Popen(...) serializes pipe creation and posix_spawn while child processes run concurrently."""
    if input is not None:
        if kwargs.get('stdin') is not None:
            raise ValueError('stdin and input arguments may not both be used.')
        kwargs['stdin'] = subprocess.PIPE
    if capture_output:
        if kwargs.get('stdout') is not None or kwargs.get('stderr') is not None:
            raise ValueError('stdout and stderr arguments may not both be used with capture_output.')
        kwargs['stdout'] = subprocess.PIPE
        kwargs['stderr'] = subprocess.PIPE
    if not kwargs.get('pass_fds'):
        kwargs.setdefault('close_fds', False)
    with _spawn_lock:
        proc = subprocess.Popen(args, **kwargs)
    with proc:
        try:
            stdout, stderr = proc.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        except BaseException:
            proc.kill()
            raise
        retcode = proc.wait()
        if check and retcode:
            raise subprocess.CalledProcessError(retcode, proc.args, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(proc.args, retcode, stdout, stderr)


CHILD_TIMEOUT = float(os.environ.get('DMSH_SHADER_TIMEOUT', '1800'))   # seconds one worker result may take; 0 leaves the waits as they were, without a clock


def running_children(limit=6):
    """This process's descendants as 'running <etime> <command>'. A Metal compile or a translator that has stopped
    answering names the shader it is working on in its arguments, which is the one thing a wait that gives up cannot
    say (GitHub issue #3661). The children that do the work are the leaves - the build hands its own command line to
    every forked worker - so leaves are listed first, identical command lines are counted once, and a long one keeps
    its head and its tail and loses the middle, because a Metal compile names its shader at the end of its arguments.
    -axo, because a build run by the NSP script has no controlling terminal and the plain ps would name nothing"""
    try:
        p = subprocess.Popen(['ps', '-axo', 'pid=,ppid=,etime=,command='], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, errors='replace')
        out = p.communicate()[0] or ''
    except (OSError, subprocess.SubprocessError):
        return []
    kids, rows = collections.defaultdict(list), []
    for line in out.splitlines():
        p2 = line.strip().split(None, 3)
        if len(p2) < 4:
            continue
        kids[p2[1]].append(p2[0])
        if p2[0] != str(p.pid):   # the ps listing names itself
            rows.append((p2[0], p2[2], p2[3]))
    mine, seen = {str(os.getpid())}, set()
    while mine:
        pid = mine.pop()
        for child in kids.get(pid, ()):
            if child in seen:
                continue
            seen.add(child); mine.add(child)
    leaf = {pid for pid in seen if not kids.get(pid)}
    named = collections.OrderedDict()
    for pid, etime, cmd in sorted((r for r in rows if r[0] in seen), key=lambda r: (r[0] not in leaf, -int(r[0]))):
        text = cmd if len(cmd) <= 180 else cmd[:60] + ' … ' + cmd[-110:]
        named.setdefault(f'running {etime} {text}', []).append(pid)
    return [f'{len(pids)} × {text}' if len(pids) > 1 else text for text, pids in named.items()][:limit]


def watch_children(timeout=CHILD_TIMEOUT):
    """A wall clock on every future result the shader build waits for. One shader whose translator or Metal compile
    never returned left the build at its last progress line with no message, no timeout and nothing to read (GitHub
    issue #3661): the batches are read in the order they were handed out, so every shader behind it waits too. This
    is installed by own_compilers.py, the wrapper the NSP script builds through, because dmsh_build.py is part of the
    chain version and a clock on a wait cannot change what is compiled"""
    if not timeout or getattr(concurrent.futures.Future.result, '_watched', False):
        return
    waited_timeout = timeout
    waited = concurrent.futures.Future.result

    def result(self, timeout=None):   # the name is the one the callers use: `future.result(timeout=...)`
        try:
            return waited(self, timeout or waited_timeout)   # a caller's own shorter timeout still stands
        except concurrent.futures.TimeoutError:
            still = running_children()
            sys.exit(f'[RED] the shader build has had no result in {waited_timeout:g} s, so it stops here instead of waiting with no message'
                     + ('; still running: ' + '; '.join(still) if still else '; no build process is running, so nothing was left to wait for')
                     + '. DMSH_SHADER_TIMEOUT=0 waits longer; DMSH_PROCS=0 builds in this process, where the command it is stuck on is the last one it starts')

    result._watched = True
    concurrent.futures.Future.result = result


def make(metal):
    """The header for a compile convention (the metal command up to its source, with -c), checked on PROBE. Returns its path, or (None, why it is not used)"""
    d = tempfile.mkdtemp(prefix='pch_', dir=os.environ.get('WORK'))   # not dmsh_*: that is the build's own temporary folder, which the NSP script's progress looks for
    atexit.register(shutil.rmtree, d, ignore_errors=True)
    h, pch, src = os.path.join(d, 'prefix.h'), os.path.join(d, 'prefix.pch'), os.path.join(d, 'probe.metal')
    with open(h, 'w') as f: f.write(HEADER)
    with open(src, 'w') as f: f.write(PROBE)
    r = spawn_run([*(a for a in metal if a != '-c'), '-x', 'metal-header', h, '-o', pch], capture_output=True, text=True)
    if r.returncode: return None, f'it does not build: {r.stderr.strip()[:200]}'
    outs = []
    for extra, name in (((), 'plain.air'), (('-include-pch', pch), 'header.air')):
        out = os.path.join(d, name)
        r = spawn_run([*metal, *extra, src, '-o', out], capture_output=True, text=True)
        if r.returncode: return None, f'a test shader does not compile: {r.stderr.strip()[:200]}'
        with open(out, 'rb') as f: outs.append(f.read())
    if outs[0] != outs[1]: return None, 'a test shader compiled with it differs'
    return pch, None


def header(metal):   # the path of the convention's header, None when it is not used (said once)
    if os.environ.get('DMSH_PCH') == '0': return None
    with _lock:   # the other workers wait for it: compiling without it would be slower than the wait
        if tuple(metal) not in _headers:
            pch, why = make(metal)
            if why: print(f'note: no precompiled Metal header for {" ".join(metal)}, so each compile takes longer: {why}', flush=True)
            _headers[tuple(metal)] = pch
        return _headers[tuple(metal)]


def _run(metal, msl, air, **kw):
    # The source on standard input, so no file name reaches the compiler: clang names a source's static initializer after its file (_GLOBAL__sub_I_<name>, which any function constant brings),
    # so the same text under two names gave two libraries, and shaders sharing a source (3,936 of Breath of the Wild's 10,560 pixel shaders, in their _bl) took the bytes of whichever compiled first
    with open(msl, 'rb') as f: return spawn_run([*metal, '-x', 'metal', '-', '-o', air], stdin=f, **kw)


def compile(metal, msl, air):
    """metal (the command up to its source, with -c) on msl → air. A compile that fails with the header runs again without it, so what a failure reports and raises (CalledProcessError) is the plain compile's"""
    pch = header(metal)
    if pch:
        r = _run([*metal, '-include-pch', pch], msl, air, capture_output=True, text=False)
        if not r.returncode:
            sys.stderr.buffer.write(cast(bytes, r.stderr)); sys.stderr.flush()
            return
    try: _run(metal, msl, air, check=True)
    except subprocess.CalledProcessError: print(f'{msl}: does not compile (the messages above say <stdin>)', file=sys.stderr, flush=True); raise
