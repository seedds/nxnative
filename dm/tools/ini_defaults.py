"""Apply guarded integer defaults to uniquely named settings in a loose INI file."""
from pathlib import PurePosixPath
import re


def config_path(settings):
    if len(settings) < 2 or len(settings[0]) != 1:
        raise ValueError('expected an INI path followed by setting, original and new value rows')
    name, = settings[0]
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or '..' in path.parts:
        raise ValueError(f'expected a relative INI path, got {name!r}')
    return path.as_posix()


def apply(data, settings):
    edits = []
    seen = set()
    for name, original, updated in settings[1:]:
        key = name.encode()
        before, after = original.encode(), updated.encode()
        if not key or key in seen or not before.isdigit() or not after.isdigit():
            raise ValueError(f'invalid or duplicate INI rule for {name!r}')
        seen.add(key)
        pattern = rb'^[ \t]*' + re.escape(key) + rb'[ \t]*=[ \t]*([^\r\n]*)'
        matches = list(re.finditer(pattern, data, re.M))
        if len(matches) != 1:
            raise ValueError(f'expected one INI setting {name}')
        match, = matches
        token = re.fullmatch(rb'([0-9]+)[ \t]*(?:[;#].*)?', match[1])
        if token is None or token[1] not in (before, after):
            raise ValueError(f'unrecognized INI value for {name}')
        start = match.start(1)
        edits.append((start, start + len(token[1]), after))
    for start, end, value in sorted(edits, reverse=True):
        data = data[:start] + value + data[end:]
    return data
