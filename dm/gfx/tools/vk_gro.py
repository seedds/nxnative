"""SPIR-V modules from Serious Engine's Vulkan shader cache in a ZIP-backed GRO."""
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import zipfile

from romfs import open

SMOLV = Path(__file__).resolve().with_name('smolv')
MAX_RECORD = 16 * 1024 * 1024
SMOL_MAGIC = b'LOMS'


def shader_members(archive):
    for entry in archive.infolist():
        folder, _, name = entry.filename.rpartition('/')
        if folder != 'ShaderCache/VLK-SPV' or not name.endswith('.shc'):
            continue
        with archive.open(entry) as member:
            if member.read(4) == SMOL_MAGIC:
                yield entry


def is_shader_archive(path, head):
    if not head.startswith(b'PK\x03\x04') or not os.fspath(path).lower().endswith('.gro'):
        return False
    try:
        with open(path, 'rb') as source, zipfile.ZipFile(source) as archive:
            return next(shader_members(archive), None) is not None
    except zipfile.BadZipFile:
        return False


def shader_modules(path):
    with tempfile.TemporaryDirectory(prefix='smolv-') as tmp:
        decoder = Path(tmp) / 'decode'
        build = subprocess.run(['xcrun', '--sdk', 'macosx', 'clang++', '-std=c++11', '-O2',
                                SMOLV / 'decode.cpp', SMOLV / 'smolv.cpp', '-o', decoder],
                               capture_output=True, text=True)
        if build.returncode:
            raise ValueError(f'SMOL-V decoder: {build.stderr.strip()}')
        with (open(path, 'rb') as source, zipfile.ZipFile(source) as archive,
              subprocess.Popen([decoder], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc):
            stdin, stdout = proc.stdin, proc.stdout
            assert stdin is not None and stdout is not None
            seen = set()
            for entry in shader_members(archive):
                if not 29 <= entry.file_size <= MAX_RECORD:
                    raise ValueError(f'{path}!{entry.filename}: invalid shader record size {entry.file_size}')
                # Serious Engine appends a four-byte footer after the SMOL-V stream.
                encoded = archive.read(entry)[:-4]
                key = hashlib.sha256(encoded).digest()
                if key in seen:
                    continue
                seen.add(key)
                stdin.write(struct.pack('<I', len(encoded)))
                stdin.write(encoded)
                stdin.flush()
                header = stdout.read(4)
                if len(header) != 4:
                    raise ValueError(f'{path}!{entry.filename}: SMOL-V decoder rejected the shader')
                size, = struct.unpack('<I', header)
                if not 24 <= size <= MAX_RECORD:
                    raise ValueError(f'{path}!{entry.filename}: invalid decoded shader size {size}')
                data = stdout.read(size)
                if len(data) != size:
                    raise ValueError(f'{path}!{entry.filename}: incomplete decoded shader')
                yield entry.filename, data
