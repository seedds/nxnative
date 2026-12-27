"""Share TotK's structural ScreenPicker fix without importing the original game's frame-step rules."""
from pathlib import Path
import runpy

_totk = runpy.run_path(str(Path(__file__).resolve().parents[1] / '0100F2C0115B6000' / 'patches.py'))
_name = 'screen-pick model finalization lifetime'
_pick, = (r for r in _totk['MATCH_STUBS']['main'] if r['name'] == _name)
_binding, = (b for b in _totk['BINDING'] if b['what'] == _name)

MATCH_STUBS = {'main': [_pick]}
BINDING = [dict(_binding, checked='Switch 2 Edition 1.4.3 main: all seven functions matched and emitted by patch_nso.py. Gameplay with the patch is untested.')]
