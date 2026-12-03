"""Set named values in Unreal Engine 3's cooked config archives."""
import struct


class Archive:
    def __init__(self, data):
        self.data = data
        self.offset = 0

    def integer(self):
        if self.offset + 4 > len(self.data):
            raise ValueError('truncated UE3 config archive')
        value, = struct.unpack_from('<i', self.data, self.offset)
        self.offset += 4
        return value

    def count(self):
        count = self.integer()
        if not 0 <= count <= (len(self.data) - self.offset) // 8:
            raise ValueError('invalid UE3 config entry count')
        return range(count)

    def string(self):
        # FString stores a signed count including the terminator, negative for UTF-16.
        length = self.integer()
        encoding, width = ('utf-16-le', 2) if length < 0 else ('latin-1', 1)
        end = self.offset + abs(length) * width
        value = self.data[self.offset:end]
        self.offset = end
        if end > len(self.data) or (length and not value.endswith(bytes(width))):
            raise ValueError('invalid UE3 config string')
        return value[:-width].decode(encoding, errors='surrogatepass'), encoding


def archive_paths(source, settings):
    if not settings or len(settings[0]) != 1 or len(settings) < 2:
        raise ValueError('expected an archive glob followed by UE3 settings')
    pattern, = settings[0]
    paths = [p.relative_to(source).as_posix() for p in sorted(source.glob(pattern))]
    if not paths:
        raise ValueError(f'no UE3 config archives match {pattern}')
    return paths


def apply(data, settings):
    wanted = {}
    for ini, section, key, old, new in settings[1:]:
        field = (ini, section, key)
        if field in wanted:
            raise ValueError(f'duplicate UE3 config rule for {ini} [{section}] {key}')
        wanted[field] = (old, new)
    archive = Archive(data)
    found = set()
    edits = []
    for _ in archive.count():
        ini, _encoding = archive.string()
        ini = ini.replace('\\', '/').rsplit('/', 1)[-1]
        for _ in archive.count():
            section, _encoding = archive.string()
            for _ in archive.count():
                key, _encoding = archive.string()
                start = archive.offset
                value, encoding = archive.string()
                field = (ini, section, key)
                if field not in wanted:
                    continue
                old, new = wanted[field]
                label = f'{ini} [{section}] {key}'
                if field in found or value not in (old, new):
                    raise ValueError(f'expected one known UE3 config value for {label}')
                found.add(field)
                if value != new:
                    payload = (new + '\0').encode(encoding)
                    length = len(payload) if encoding == 'latin-1' else -(len(payload) // 2)
                    edits.append((start, archive.offset, struct.pack('<i', length) + payload))
    if archive.offset != len(data):
        raise ValueError('trailing bytes in UE3 config archive')
    if missing := wanted.keys() - found:
        ini, section, key = min(missing)
        raise ValueError(f'missing UE3 config setting {ini} [{section}] {key}')
    if not edits:
        return data
    result = bytearray(data)
    for start, end, payload in reversed(edits):
        result[start:end] = payload
    return bytes(result)
