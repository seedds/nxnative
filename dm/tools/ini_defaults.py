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


def _split_section(name):
    """Optional '[SECTION] key' (or '[] key' for the unnamed global section before any header)."""
    if name.startswith('[') and ']' in name:
        end = name.index(']')
        return name[1:end].strip(), name[end + 1:].strip()
    return None, name


def _section_spans(data):
    """Map each byte range of an INI file to its active section name ('' before the first [section])."""
    spans = []
    cur = ''
    start = 0
    for m in re.finditer(rb'^[ \t]*\[([^\]\r\n]*)\][ \t]*\r?$', data, re.M):
        spans.append((start, m.start(), cur))
        cur = m[1].strip().decode('utf-8', 'replace')
        start = m.end()
    spans.append((start, len(data), cur))
    return spans


def apply(data, settings):
    edits = []
    seen = set()
    spans = None
    for name, original, updated in settings[1:]:
        section, raw_key = _split_section(name)
        key = raw_key.encode()
        before, after = original.encode(), updated.encode()
        norm = (section, raw_key)
        if not key or norm in seen or not before.isdigit() or not after.isdigit():
            raise ValueError(f'invalid or duplicate INI rule for {name!r}')
        seen.add(norm)
        rx = re.compile(rb'^[ \t]*' + re.escape(key) + rb'(?:[ \t]*=[ \t]*|[ \t]+)([^\r\n]*)', re.M)
        if section is None:
            matches = list(rx.finditer(data))
        else:
            if spans is None:
                spans = _section_spans(data)
            matches = []
            for lo, hi, sec in spans:
                if sec == section:
                    matches.extend(rx.finditer(data, lo, hi))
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
