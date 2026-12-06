"""Adapt the mismatched script sources supplied with Witcher 3 Switch 2 5.01."""
from hashlib import sha256
import re


MAIN = 'e0df3f754b88def75996b4d3fa50303b'
TYPE_ROOT = 'content/content0/scripts'
COOKED = 'content/content0/cookedfinal.redscripts'
COOKED_SHA = 'db893544ba70a39cec03147cd513a125dae418af62e6e2bab4c3e67a20ae0bf2'

# The engine registers EAreaName itself. Its Switch executable lacks the
# marketing bindings and the two email methods. Keep the rest of the supplied
# sources so the engine compiles its own bytecode against its native registry.
SOURCES = (
    ('areaTypes.ws', '1c72e208da1979f18b9a6b5618cfbf9fdd59a351712cf372b827d636dad20759',
     rb'(?ms)^enum EAreaName\s*\{.*?^\}[ \t]*\r?\n', 1),
    ('r4Game.ws', '2ef3b7fa1c7d0df94c1b1c72731c579489a2d814cbdd40c6cd5a6423a2b77fb1',
     rb'(?m)^[ \t]*import final function GetMarketingProxy\([^\n]+\r?\n', 1),
    ('gui/data/MarketingPopupData.ws', '140cf953d1e85bb164a96138ed85e181b9b71449d77835839ded819740a0b764',
     rb'(?m)^[ \t]*theGame\.GetMarketingProxy\(\)\.[^\n]+\r?\n', 3),
    ('gui/main_menu/ingameMenu.ws', '21aa28bc9b7171426429483321115fbf54ae92d51f6bbb46a69ff995f2b93f57',
     rb'(?m)^[ \t]*theGame\.GetMarketingProxy\(\)\.[^\n]+\r?\n', 3),
    ('systems/marketing.ws', '5282198fc6e2d042f74f543d625ac543408f5d8a8b4f11ef1dde841d62d604e3',
     rb'(?s)import class CR4MarketingScriptProxy\b.*', 1),
    ('systems/modHandlerSystem.ws', '7e43e7e446c7eea3f9f472a9470a3f0a8749a61496821c1f1aef39fac1d65254',
     rb'(?m)^[ \t]*import function (?:RequestEmailAuthAsync|AuthenticateUserEmailAsync)\([^\n]+\r?\n', 2),
    ('gui/data/ModPopupData.ws', '07a3121929b6277cb33fc71fbc4dd77a2cc541914fc3a7fdaae0ae90a895a54a',
     rb'(?m)^[ \t]*theGame\.GetModHandlerSystem\(\)\.(?:RequestEmailAuthAsync|AuthenticateUserEmailAsync)\([^\n]+\r?\n', 2),
)


def matches(source):
    cooked = source / COOKED
    return cooked.is_file() and sha256(cooked.read_bytes()).hexdigest() == COOKED_SHA


def script_changes(source, image):
    changes = []
    for relative, expected, pattern, count in SOURCES:
        path = f'{TYPE_ROOT}/game/{relative}'
        key = image.find(path)
        original = (source / path).read_bytes()
        if sha256(original).hexdigest() != expected:
            raise ValueError(f'unrecognized script revision: {path}')
        updated, found = re.subn(pattern, b'', original)
        if found != count:
            raise ValueError(f'expected {count} script bindings to remove from {path}, found {found}')
        changes.append((key, updated))
    return changes
