"""Set native defaults in KT Engine's Switch device table."""

import re


PATH = 'COMMON/SETTINGS/SETTINGS.CFG'
DEVICE = re.compile(rb'^Engine\.Device[ \t]*=[ \t\r\n]*\{(?P<body>.*?)^\}', re.M | re.S)
SWITCH = re.compile(rb'^(?P<indent>[ \t]+)Switch[ \t]*=[ \t\r\n]*\{(?P<body>[^{}]*)^(?P=indent)\}', re.M)
VSYNC = re.compile(rb'^[ \t]+VSyncMode[ \t]*=[ \t]*"(?P<value>[^"]+)"', re.M)
MODES = (b'E_VSYNCMODE_30FPS', b'E_VSYNCMODE_60FPS')


def _only(pattern, data, label):
    matches = list(pattern.finditer(data))
    if len(matches) != 1:
        raise ValueError(f'expected one {label} in the KT Engine settings')
    return matches[0]


def apply(data, settings):
    if len(settings) != 1 or len(settings[0]) != 2 or settings[0][0] != 'VSyncMode':
        raise ValueError('expected a single VSyncMode default for Engine.Device.Switch')
    value = settings[0][1].encode('utf-8')
    if value not in MODES:
        raise ValueError('expected the native 30 or 60 fps VSyncMode')

    device = _only(DEVICE, data, 'Engine.Device table')
    switch = _only(SWITCH, device['body'], 'Switch device table')
    mode = _only(VSYNC, switch['body'], 'Switch VSyncMode')
    if mode['value'] not in MODES:
        raise ValueError('unrecognized Switch VSyncMode')
    base = device.start('body') + switch.start('body')
    return data[:base + mode.start('value')] + value + data[base + mode.end('value'):]
