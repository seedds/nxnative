"""The C# fixtures that call the shader translator's internal passes (goto_conditions, native_functions, ast_optimizer, rt_surfaces, rt_control_flow), built once into one program.
Each used to compile the whole translator for itself, 20 to 40 s apiece on GitHub's runner. The build is kept in the temporary folder under a digest of its sources and of the
.NET SDK; tests that start together wait for the first one's build. Run as a script it builds and prints the program's path."""
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
PROJECT = HERE / 'translator_fixtures/TranslatorFixtures.csproj'
FIXTURES = ('goto_conditions', 'native_functions', 'ast_optimizer', 'rt_surfaces', 'rt_control_flow')
RYU = HERE.parents[1] / 'third_party/ryujinx/src'


def dotnet() -> str:
    """The .NET SDK the fixtures build with; skips the test without one."""
    exe = shutil.which(os.environ.get('DMSH_TEST_DOTNET', 'dotnet'))
    if not exe: raise unittest.SkipTest('needs .NET SDK 10 or newer')
    version = subprocess.run([exe, '--version'], capture_output=True, text=True)
    major = version.stdout.strip().split('.')[0]
    if version.returncode or not major.isdigit() or int(major) < 10: raise unittest.SkipTest('needs .NET SDK 10 or newer')
    return exe


def program() -> list[str]:
    """The command that runs the built fixtures: append a fixture's name and its arguments."""
    exe = dotnet()
    shader = Path(os.environ['DMSH_TEST_RYU_SRC']).resolve() if os.environ.get('DMSH_TEST_RYU_SRC') else RYU / 'Ryujinx.Graphics.Shader'
    h = hashlib.sha256(subprocess.run([exe, '--version'], capture_output=True).stdout + str(shader).encode())
    for root in (PROJECT.parent, *(HERE / f for f in FIXTURES), shader, RYU / 'Ryujinx.Common', RYU / 'Spv.Generator'):
        for p in sorted(root.rglob('*')):
            if p.suffix in ('.cs', '.csproj', '.glsl') and not {'obj', 'bin'} & set(p.relative_to(root).parts): h.update(str(p).encode() + b'\0' + p.read_bytes())
    out = Path(tempfile.gettempdir()) / f'nxnative-translator-fixtures-{h.hexdigest()[:16]}'
    dll = out / 'bin/TranslatorFixtures.dll'
    out.mkdir(exist_ok=True)
    with open(out / 'lock', 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (out / 'built').exists():
            r = subprocess.run([exe, 'build', str(PROJECT), '-c', 'Release', '--disable-build-servers', '-p:UseSharedCompilation=false', f'-p:RyuSrc={shader}',
                                '--artifacts-path', str(out / 'artifacts'), '-o', str(dll.parent)], capture_output=True, text=True)
            if r.returncode: raise AssertionError(f'the translator fixtures do not build:\n{r.stdout}\n{r.stderr}')
            (out / 'built').touch()
    return [exe, str(dll)]


if __name__ == '__main__':
    print(program()[1])
