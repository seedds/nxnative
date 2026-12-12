"""Execute Ocarina of Time's screen-shape stub for the movie's viewport on ARM64, without game files: the title screen's background and the opening are a 16:9
movie drawn into the whole frame, so on a taller screen the stub keeps its viewport 16:9 about the centre, and leaves it alone at 16:9 or with the shape off.

Optional dependency: unicorn. On macOS its JIT needs execution outside the sandbox.
"""
import importlib
import importlib.util
import math
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    uc = importlib.import_module('unicorn')
    arm = importlib.import_module('unicorn.arm64_const')
except ImportError:
    uc = arm = None

spec = importlib.util.spec_from_file_location('ocarina_patches', Path(__file__).resolve().parents[2] / 'games/0400486024DEC000/patches.py')
assert spec is not None and spec.loader is not None
patch = importlib.util.module_from_spec(spec); spec.loader.exec_module(patch)
OTHERS = patch.MATCH_FRAME_STEP['main'][0]['others']
FUNCTIONS = {name: 0x100000 + i * 0x10000 for i, name in enumerate(OTHERS)}


def record_hooks(others):
    sites, capabilities, cursor = {}, set(), [0x8000000]

    def emit(_word):
        cursor[0] += 4

    ctx = types.SimpleNamespace(here=lambda: cursor[0], emit=emit, site=sites.__setitem__, put=lambda off, words, why: None,
                                state=0x9000000, base=0, others=others, capabilities=capabilities)
    patch.frame_step(ctx)
    return sites, capabilities


class Placement(unittest.TestCase):
    def test_movie_draw_site(self):
        # the movie's draw is one of the screen shape's functions, and its stub replaces the instruction after the viewport is built (ldp x9, x8, [x19, #0x18] at +0x64)
        self.assertEqual(OTHERS['movie draw']['size'], 0x158)
        sites, capabilities = record_hooks(FUNCTIONS)
        self.assertEqual(sites[FUNCTIONS['movie draw'] + 0x64], '69a241a9')
        self.assertIn('SCREEN_ASPECT', capabilities)

    def test_missing_decoder_path_retains_taller_shapes(self):
        _, capabilities = record_hooks(FUNCTIONS | {'movie decoder path': None})
        self.assertIn('SCREEN_ASPECT', capabilities)
        self.assertNotIn('SCREEN_ASPECT_WIDE', capabilities)

    def test_any_missing_aspect_match_leaves_all_aspect_hooks_out(self):
        render_scale = FUNCTIONS['render scale']
        other_sites = {0xe4, FUNCTIONS['dynamic resolution'], render_scale + 0xce4, render_scale + 0xd48}
        for name in patch.screen_shape_functions:
            with self.subTest(name=name):
                sites, capabilities = record_hooks(FUNCTIONS | {name: None})
                self.assertEqual(set(sites), other_sites)
                self.assertEqual(capabilities, {'DYNAMIC_RESOLUTION', 'FRAME_STEP_120'})

    def test_aspect_does_not_need_dynamic_resolution(self):
        sites, _ = record_hooks(FUNCTIONS)
        for name in ('dynamic resolution', 'dynamic resolution update'):
            with self.subTest(name=name):
                without_drs, capabilities = record_hooks(FUNCTIONS | {name: None})
                self.assertEqual(set(without_drs), set(sites) - {FUNCTIONS['dynamic resolution']})
                self.assertEqual(capabilities, {'FRAME_STEP_120', 'SCREEN_ASPECT', 'SCREEN_ASPECT_WIDE'})


class Arm64ScreenShape(unittest.TestCase):
    base, area, state, frame = 0x4000000, 0x2000000, 0x9000000, 0xa000000
    movie = 0x3b5c710

    def setUp(self):
        assert uc is not None and arm is not None
        self.arm = arm
        self.u = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
        for a, n in ((self.base, 0x4000000), (self.state, 0x1000), (self.frame, 0x1000)):
            self.u.mem_map(a, n)
        self.cursor = self.area
        ctx = types.SimpleNamespace(here=lambda: self.cursor, emit=self.emit, site=lambda off, orig: None, put=self.put, state=self.state - self.base,
                                    others=FUNCTIONS | {'movie draw': self.movie}, capabilities=set())
        patch.screen_shape(ctx)

    def emit(self, w):
        self.u.mem_write(self.base + self.cursor, struct.pack('<I', w)); self.cursor += 4

    def put(self, off, words, why):
        self.u.mem_write(self.base + off, struct.pack('<' + 'I' * len(words), *words))


@unittest.skipIf(uc is None, 'optional ARM64 execution dependency: unicorn')
class MovieViewport(Arm64ScreenShape):
    def run_viewport(self, oh, rect, *, wide=False, movie=b'Dm_Kokiri_0000'):
        self.u.mem_write(self.state + 0x48, struct.pack('<I', oh))
        self.u.mem_write(self.state + 0xa0, struct.pack('<I', 2520 if wide else 0))
        player, wrapper, decoder, path = (self.frame + off for off in (0x200, 0x300, 0x400, 0xa00))
        self.u.reg_write(self.arm.UC_ARM64_REG_X20, player)
        for addr, ptr in ((player + 0x10, wrapper), (wrapper, decoder), (decoder + 0x3b0, path)):
            self.u.mem_write(addr, struct.pack('<Q', ptr))
        self.u.mem_write(path, b'content:/Event/Movie/' + movie + b'.webm\0')
        self.u.mem_write(self.frame + 0x100 - 0x28 + 8, struct.pack('<4f', *rect))
        self.u.reg_write(self.arm.UC_ARM64_REG_X29, self.frame + 0x100)
        self.u.reg_write(self.arm.UC_ARM64_REG_X19, self.frame + 0x800)
        end = self.base + self.movie + 0x68
        self.u.emu_start(end - 4, end, count=100)
        self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_PC), end)
        return struct.unpack('<4f', self.u.mem_read(self.frame + 0x100 - 0x28 + 8, 16))

    def test_taller_screens_keep_the_movie_16_9(self):
        self.assertEqual(self.run_viewport(1440, (0, 0, 2560, 1920)), (0, 240, 2560, 1680))   # 4:3: bars of 240 above and below
        self.assertEqual(self.run_viewport(1200, (0, 0, 2560, 1600)), (0, 80, 2560, 1520))    # 16:10
        self.assertEqual(self.run_viewport(1280, (0, 0, 1920, 1280)), (0, 100, 1920, 1180))   # 3:2 at 1920 wide

    def test_16_9_and_shape_off_stay(self):
        self.assertEqual(self.run_viewport(1440, (0, 0, 2560, 1440)), (0, 0, 2560, 1440))     # a 16:9 frame
        self.assertEqual(self.run_viewport(0, (0, 0, 2560, 1920)), (0, 0, 2560, 1920))        # shape off (oh 0): the game's own

    def test_ultrawide_crops_only_the_title_loop(self):
        rect = (8, 16, 3368, 1456)
        self.assertEqual(self.run_viewport(0, rect, wide=True, movie=b'Dm_Title_0005'), (8, -209, 3368, 1681))
        self.assertEqual(self.run_viewport(0, rect, wide=True, movie=b'Dm_Title_0045'), (408, 16, 2968, 1456))
        self.assertEqual(self.run_viewport(0, rect, wide=True), (408, 16, 2968, 1456))


@unittest.skipIf(uc is None, 'optional ARM64 execution dependency: unicorn')
class UltrawidePanes(Arm64ScreenShape):
    def test_wide_menu_backdrops_and_captures_keep_their_height(self):
        pane, res, rec, name = (self.frame + off for off in (0, 0x100, 0x200, 0x300))
        for reg, addr in ((self.arm.UC_ARM64_REG_X19, pane), (self.arm.UC_ARM64_REG_X27, res), (self.arm.UC_ARM64_REG_X28, rec)):
            self.u.reg_write(reg, addr)
        self.u.mem_write(res + 0x18, struct.pack('<Q', name))
        self.u.mem_write(self.state + 0xb4, struct.pack('<f', 21 / 16))
        site = self.base + FUNCTIONS['pane constructor'] + 0x3f0
        for active, layout, kind, width, height, expected in (
                (False, b'MenuBG_00', 5, 3840, 2160, 3840),
                (True, b'MenuBG_00', 5, 3840, 2160, 5040),
                (True, b'TitleMenuBG_00', 1, 3840, 2160, 5040),
                (False, b'MessageLog_01', 1, 3840, 2160, 3840),
                (True, b'MessageLog_01', 1, 3840, 2160, 5040),
                (True, b'MessageLog_01', 5, 3840, 2160, 5040),
                (True, b'MessageLog_01', 4, 3840, 2160, 3840),  # text scissor
                (True, b'MessageLog_01', 0, 3840, 2160, 3840),  # text list
                (True, b'ShortCutBG_00', 5, 3840, 2160, 5040),
                (True, b'SystemBG_00', 5, 3840, 2160, 5040),
                (True, b'SystemBG_00', 1, 3840, 2160, 5040),
                (True, b'GameOver_00', 5, 3840, 2160, 5040),
                (True, b'GameOver_00', 5, 3140, 614, 3140),
                (True, b'StaffRoll_00', 5, 3840, 2160, 5040),
                (True, b'StaffRollEnd_00', 1, 3840, 2160, 5040),
                (True, b'ChallengeMenu_01', 1, 4080, 2160, 5355),
                (True, b'MiniGameFinish_00', 1, 3840, 480, 5040),
                (True, b'MessageDialog_00', 1, 3840, 1200, 5040),
                (True, b'EventFade_00', 1, 3840, 2160, 5040),
                (True, b'MenuOverlay_00', 1, 3840, 658, 5040),
                (True, b'SystemOverlay_00', 1, 3840, 200, 5040),
                (True, b'MapMenu_00', 1, 3928, 2160, 5155.5),
                (True, b'MapMenu_00', 5, 3000, 3000, 3000),
                (True, b'PlusMenu_00', 1, 9200, 2200, 9200)):
            with self.subTest(active=active, layout=layout, kind=kind, width=width, height=height):
                self.u.mem_write(self.state + 0xa0, struct.pack('<I', 2520 if active else 0))
                self.u.mem_write(name, layout + b'\0')
                self.u.mem_write(rec + 0x2c, struct.pack('<2f4xI', width, height, kind << 7))
                self.u.reg_write(self.arm.UC_ARM64_REG_S0, struct.unpack('<I', struct.pack('<f', height))[0])
                self.u.reg_write(self.arm.UC_ARM64_REG_S2, struct.unpack('<I', struct.pack('<f', width))[0])
                self.u.emu_start(site, site + 4, count=256)
                self.assertEqual(struct.unpack('<2f', self.u.mem_read(pane + 0x58, 8)), (expected, height))

        self.u.mem_write(name, b'MapMenu_00\0')
        self.u.mem_write(rec + 0x2c, struct.pack('<2f4xI', 1200, 2160, 1 << 7))
        self.u.reg_write(self.arm.UC_ARM64_REG_S0, struct.unpack('<I', struct.pack('<f', 2160))[0])
        self.u.reg_write(self.arm.UC_ARM64_REG_S2, struct.unpack('<I', struct.pack('<f', 1200))[0])
        for active, x, expected in ((False, -2040, -2040), (True, -2040, -2640), (True, 2040, 2640), (True, 0, 0)):
            with self.subTest(active=active, x=x):
                self.u.mem_write(self.state + 0xa0, struct.pack('<I', 2520 if active else 0))
                self.u.mem_write(pane + 0x6c, struct.pack('<2f', x, 17))
                self.u.emu_start(site, site + 4, count=256)
                self.assertEqual(struct.unpack('<2f', self.u.mem_read(pane + 0x58, 8)), (1200, 2160))
                self.assertEqual(struct.unpack('<2f', self.u.mem_read(pane + 0x6c, 8)), (expected, 17))



@unittest.skipIf(uc is None, 'optional ARM64 execution dependency: unicorn')
class PaneGuard(Arm64ScreenShape):
    def run_load_window(self, *, name=b'N_SlideList_00', kind=7, authored_height=1984.0, count=7, active=True):
        # A retail-shaped synthetic pane array with the Load list window at index 5.
        layout, res, nodes = self.frame, self.frame + 0x180, self.frame + 0x400
        records, names, record = self.frame + 0x200, self.frame + 0x240, self.frame + 0x980
        pane = nodes + 5 * 0xb0
        title, node_name = self.frame + 0x900, self.frame + 0x930
        for addr, fmt, value in (
            (self.state + 0x48, 'I', 1440 if active else 0), (self.state + 0x5c, 'f', 4 / 3),
            (pane + 0x18, 'Q', layout), (pane + 0xa8, 'I', kind << 22), (pane + 0x5c, 'f', 1984.0),
            (layout + 0x10, 'Q', res), (layout + 0x100, 'Q', nodes), (layout + 0x13c, 'H', count),
            (res, 'I', 0x004c4955), (res + 0x18, 'Q', title), (res + 0x20, 'Q', names), (res + 0x28, 'Q', records), (res + 0x38, 'I', 7),
            (records + 5 * 8, 'Q', record), (names + 5 * 8, 'Q', node_name),
            (record + 0x38, 'I', 7 << 7), (record + 0x30, 'f', authored_height),
        ):
            self.u.mem_write(addr, struct.pack('<' + fmt, value))
        self.u.mem_write(title, b'SystemLoadList_00\0')
        self.u.mem_write(node_name, name + b'\0')
        self.u.reg_write(self.arm.UC_ARM64_REG_X19, pane)
        self.u.reg_write(self.arm.UC_ARM64_REG_SP, self.frame + 0xf00 if active else 0)
        site = self.base + FUNCTIONS['pane global matrix'] + 0x3b0
        self.u.emu_start(site, site + 4, count=1000)
        self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_PC), site + 4)
        return struct.unpack('<f', self.u.mem_read(pane + 0x5c, 4))[0]

    def test_only_the_reviewed_pane_can_change_height(self):
        self.assertEqual(self.run_load_window(name=b'N_Other_00'), 1984.0)
        self.assertEqual(self.run_load_window(kind=1), 1984.0)
        self.assertEqual(self.run_load_window(authored_height=1700.0), 1984.0)
        self.assertEqual(self.run_load_window(count=5), 1984.0)
        self.assertAlmostEqual(self.run_load_window(), 2344.0, places=3)

    def test_shape_off_replays_without_stack_or_call(self):
        self.assertEqual(self.run_load_window(active=False), 1984.0)


@unittest.skipIf(uc is None, 'optional ARM64 execution dependency: unicorn')
class ShapeAnchorRules(Arm64ScreenShape):
    def run_pane(self, *, title: bytes = b'ShortCutBG_00', index: int = 3, name: bytes = b'C_CaptureBG_00',
                 kind: int = 5, authored_kind: int | None = None, height: float = 2160.0, width: float = 3840.0,
                 live_width: float | None = None, live_height: float | None = None,
                 oh: int = 1200, sy: float = 1.0, tx: float = 0.0, ty: float = 0.0, tz: float = 0.0,
                 count: int = 8, res_count: int | None = None):
        # Synthetic pane array with one indexed pane (up to 128 nodes); global matrix rides in q0-q3 (columns).
        area = 0xb000000
        if not hasattr(self, 'pane_area'):
            self.u.mem_map(area, 0x8000)
            self.pane_area = area
        layout, res, nodes = area, area + 0x180, area + 0x1000
        records, names, record = area + 0x200, area + 0x600, area + 0xc00
        pane = nodes + index * 0xb0
        title_addr, node_name = area + 0xd00, area + 0xd40
        akind = kind if authored_kind is None else authored_kind
        lw = width if live_width is None else live_width
        lh = height if live_height is None else live_height
        rcount = count if res_count is None else res_count
        for addr, fmt, value in (
            (self.state + 0x48, 'I', oh), (self.state + 0x5c, 'f', (16 / 9) / (1920 / oh) if oh else 1.0),
            (pane + 0x18, 'Q', layout), (pane + 0xa8, 'I', kind << 22),
            (pane + 0x58, 'f', lw), (pane + 0x5c, 'f', lh),
            (layout + 0x10, 'Q', res), (layout + 0x100, 'Q', nodes), (layout + 0x13c, 'H', count),
            (res, 'I', 0x004c4955), (res + 0x18, 'Q', title_addr), (res + 0x20, 'Q', names), (res + 0x28, 'Q', records), (res + 0x38, 'I', rcount),
            (records + index * 8, 'Q', record), (names + index * 8, 'Q', node_name),
            (record + 0x38, 'I', akind << 7), (record + 0x30, 'f', height), (record + 0x2c, 'f', width),
        ):
            self.u.mem_write(addr, struct.pack('<' + fmt, value))
        self.u.mem_write(title_addr, title + b'\0')
        self.u.mem_write(node_name, name + b'\0')

        def pack_q(*vals: float) -> int:
            return int.from_bytes(struct.pack('<4f', *vals), 'little')

        self.u.reg_write(self.arm.UC_ARM64_REG_Q0, pack_q(1.0, 0.0, 0.0, 0.0))
        self.u.reg_write(self.arm.UC_ARM64_REG_Q1, pack_q(0.0, sy, 0.0, 0.0))
        self.u.reg_write(self.arm.UC_ARM64_REG_Q2, pack_q(0.0, 0.0, 1.0, 0.0))
        self.u.reg_write(self.arm.UC_ARM64_REG_Q3, pack_q(tx, ty, tz, 1.0))
        self.u.reg_write(self.arm.UC_ARM64_REG_X19, pane)
        self.u.reg_write(self.arm.UC_ARM64_REG_SP, self.frame + 0xf00 if oh else 0)
        site = self.base + FUNCTIONS['pane global matrix'] + 0x3b0
        self.u.emu_start(site, site + 4, count=2000)
        self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_PC), site + 4)
        y_col = struct.unpack('<4f', self.u.reg_read(self.arm.UC_ARM64_REG_Q1).to_bytes(16, 'little'))
        t_col = struct.unpack('<4f', self.u.reg_read(self.arm.UC_ARM64_REG_Q3).to_bytes(16, 'little'))
        out_h = struct.unpack('<f', self.u.mem_read(pane + 0x5c, 4))[0]
        return y_col[1], t_col[:3], out_h

    def test_fullscreen_capture_scales_for_any_3840x2160_capture(self):
        for oh, want in ((1200, 10 / 9), (1344, 1344 / 1080), (1440, 4 / 3), (1080, 1.0), (0, 1.0)):
            with self.subTest(oh=oh):
                sy, t, _ = self.run_pane(oh=oh)
                self.assertAlmostEqual(sy, want, places=5)
                self.assertEqual(t, (0.0, 0.0, 0.0))
        for title, index, name in (
            (b'ShortCutBG_00', 2, b'C_CaptureClearBG_00'),
            (b'MenuBG_00', 2, b'C_Capture_00'),
            (b'SystemBG_00', 3, b'C_Capture_00'),
            (b'MessageLog_01', 1, b'C_Capture_00'),
            (b'GameOver_00', 1, b'C_CaptureBG_00'),
            (b'StaffRollEnd_00', 2, b'C_Capture_00'),
            (b'TitleMenuBG_00', 3, b'C_Capture_00'),
        ):
            with self.subTest(title=title):
                sy, _, _ = self.run_pane(title=title, index=index, name=name)
                self.assertAlmostEqual(sy, 10 / 9, places=5)
        # Non-3840x2160 captures, non-CAPTURE panes, and count mismatches stay at 1.0.
        self.assertEqual(self.run_pane(kind=1)[0], 1.0)
        self.assertEqual(self.run_pane(authored_kind=1)[0], 1.0)
        self.assertEqual(self.run_pane(width=1240.0, height=700.0)[0], 1.0)
        self.assertEqual(self.run_pane(width=1646.0, height=2160.0)[0], 1.0)
        self.assertEqual(self.run_pane(height=2000.0)[0], 1.0)
        self.assertEqual(self.run_pane(res_count=7)[0], 1.0)

    def test_item_select_shade_and_back_prompt_move_to_bottom_edge(self):
        for oh, y in ((1200, -1200.0), (1344, -1344.0), (1440, -1440.0), (1080, -1080.0), (0, -1080.0)):
            with self.subTest(pane='P_Bg_00', oh=oh):
                sy, t, _ = self.run_pane(title=b'ShortCut_01', index=1, name=b'P_Bg_00', kind=1,
                                         width=3840.0, height=1362.0, ty=-1080.0, count=14, oh=oh)
                self.assertEqual(sy, 1.0)
                self.assertAlmostEqual(t[1], y, places=3)
        self.assertEqual(self.run_pane(title=b'ShortCut_01', index=1, name=b'P_Bg_00', kind=1,
                                       width=3840.0, height=1360.0, ty=-1080.0, count=14)[1][1], -1080.0)
        self.assertEqual(self.run_pane(title=b'ShortCut_01', index=1, name=b'P_Other_00', kind=1,
                                       width=3840.0, height=1362.0, ty=-1080.0, count=14)[1][1], -1080.0)
        for oh, y in ((1200, -1137.0), (1440, -1377.0), (1080, -1017.0), (0, -1017.0)):
            with self.subTest(pane='Pa_Guide_02', oh=oh):
                _, t, _ = self.run_pane(title=b'ShortCut_01', index=5, name=b'Pa_Guide_02', kind=6,
                                        width=200.0, height=200.0, tx=1795.0, ty=-1017.0, count=14, oh=oh)
                self.assertAlmostEqual(t[1], y, places=3)
        self.assertEqual(self.run_pane(title=b'ShortCut_01', index=5, name=b'Pa_Guide_02', kind=1,
                                       width=200.0, height=200.0, tx=1795.0, ty=-1017.0, count=14)[1][1], -1017.0)
        self.assertEqual(self.run_pane(title=b'ShortCut_01', index=5, name=b'Pa_Guide_01', kind=6,
                                       width=200.0, height=200.0, tx=1795.0, ty=-1017.0, count=14)[1][1], -1017.0)

    def test_loading_icon_moves_to_bottom_edge(self):
        for oh, y in ((1200, -1056.0), (1440, -1296.0), (1080, -936.0), (0, -936.0)):
            with self.subTest(oh=oh):
                _, t, _ = self.run_pane(title=b'LoadingFade_00', index=3, name=b'N_IconIn_00', kind=0,
                                        width=200.0, height=200.0, tx=1778.0, ty=-936.0, count=12, oh=oh)
                self.assertAlmostEqual(t[1], y, places=3)
                if oh == 0:
                    self.assertEqual(t[2], 0.0)
                elif oh > 1080:
                    self.assertAlmostEqual(t[2], -5 / 1024, places=6)
        self.assertEqual(self.run_pane(title=b'LoadingFade_00', index=2, name=b'P_Fade_00', kind=1,
                                       width=3840.0, height=2160.0, count=12)[1][1], 0.0)
        self.assertEqual(self.run_pane(title=b'LoadingOther_00', index=3, name=b'N_IconIn_00', kind=0,
                                       width=200.0, height=200.0, tx=1778.0, ty=-936.0, count=12)[1][1], -936.0)

    def test_dungeon_minimap_icons_move_with_minimap(self):
        for oh, y, z in ((1200, -810.0, -5 / 1024), (1440, -1050.0, -5 / 1024), (1080, -690.0, -3 / 1024), (0, -690.0, -3 / 1024)):
            with self.subTest(oh=oh):
                _, t, _ = self.run_pane(title=b'MapMenu_00', index=86, name=b'N_PatternDungeonMini_01', kind=0,
                                        width=60.0, height=80.0, count=102, tx=1536.0, ty=-690.0, tz=-3 / 1024, oh=oh)
                self.assertAlmostEqual(t[0], 1536.0, places=3)
                self.assertAlmostEqual(t[1], y, places=3)
                self.assertAlmostEqual(t[2], z, places=6)
        self.assertEqual(self.run_pane(title=b'MapMenu_00', index=86, name=b'N_PatternDungeonMini_01', kind=0,
                                       width=60.0, height=80.0, count=102, tx=0.0, ty=0.0, tz=-3 / 1024)[1][1], 0.0)
        self.assertEqual(self.run_pane(title=b'MapMenu_00', index=86, name=b'N_PatternDungeonMini_01', kind=0,
                                       width=60.0, height=80.0, count=102, tx=1536.0, ty=-690.0, tz=-5 / 1024)[1][1], -690.0)
        self.assertEqual(self.run_pane(title=b'MapMenu_00', index=86, name=b'N_PatternDungeon_01', kind=0,
                                       width=60.0, height=80.0, count=102, tx=1536.0, ty=-690.0, tz=-3 / 1024)[1][1], -690.0)
        self.assertAlmostEqual(self.run_pane(title=b'MapMenu_00', index=82, name=b'N_MapIcon_00', kind=0,
                                             width=60.0, height=80.0, count=102, tx=1536.0, ty=-690.0, tz=-3 / 1024)[1][1], -810.0, places=3)

    def test_options_backdrop_extends_scissor_symmetrically_and_anchors_bg_up(self):
        for oh in (0, 1080, 1200, 1344, 1440):
            extra = max(0.0, float(oh - 1080)) if oh else 0.0
            with self.subTest(oh=oh):
                sy, t, h = self.run_pane(title=b'SystemOption_00', index=4, name=b'S_Scissor_00', kind=4,
                                         width=2200.0, height=2160.0, count=17, oh=oh)
                self.assertEqual(sy, 1.0)
                self.assertEqual(t[1], 0.0)
                self.assertAlmostEqual(h, 2160.0 + 2.0 * extra, places=3)
                # Idempotent on repeated frames with the expanded live height.
                _, t2, h2 = self.run_pane(title=b'SystemOption_00', index=4, name=b'S_Scissor_00', kind=4,
                                          width=2200.0, height=2160.0, live_height=h, count=17, oh=oh)
                self.assertEqual((t2[1], h2), (0.0, h))
                # Top-origin P_OptionBg_00 moves UP by extra so its top stays above the header at 4:3 while its bottom stays below -1080 - extra.
                _, bg_t, bg_h = self.run_pane(title=b'SystemOption_00', index=5, name=b'P_OptionBg_00', kind=1,
                                              width=2240.0, height=5000.0, ty=1240.0, tz=t[2], count=17, oh=oh)
                self.assertAlmostEqual(bg_t[1], 1240.0 + extra, places=3)
                self.assertEqual(bg_h, 5000.0)
        # Wrong name or animated live width leaves S_Scissor_00 untouched.
        self.assertEqual(self.run_pane(title=b'SystemOption_00', index=4, name=b'Other_00', kind=4,
                                       width=2200.0, height=2160.0, count=17, oh=1440)[2], 2160.0)
        self.assertEqual(self.run_pane(title=b'SystemOption_00', index=4, name=b'S_Scissor_00', kind=4,
                                       width=2200.0, height=2160.0, live_width=2199.0, count=17, oh=1440)[2], 2160.0)

    def test_threads_of_time_and_key_items_shades_take_screen_height(self):
        # 4080x2160 shades and tab-switch fades, outside layout calc matrix's 16:9 test, take the screen's height about their centre.
        for title, count, index, name in (
            (b'ChallengeMenu_01', 22, 5, b'P_ChangeFade_00'), (b'ChallengeMenu_01', 22, 16, b'P_NotOpen_00'),
            (b'ChallengeMenu_01', 22, 19, b'W_Vignette_00'), (b'ChallengeMenu_01', 22, 20, b'W_Vignette_01'),
            (b'ImportantMenu_01', 31, 3, b'P_NotOpen_00'), (b'ImportantMenu_01', 31, 6, b'W_Window_00'),
            (b'ImportantMenu_01', 31, 24, b'P_Overlay_00'),
        ):
            for oh, want in ((1200, 10 / 9), (1344, 1344 / 1080), (1440, 4 / 3), (1080, 1.0), (0, 1.0)):
                with self.subTest(title=title, name=name, oh=oh):
                    sy, t, _ = self.run_pane(title=title, index=index, name=name, kind=1, width=4080.0, height=2160.0, count=count, oh=oh)
                    self.assertAlmostEqual(sy, want, places=5)
                    self.assertEqual(t[1], 0.0)
            with self.subTest(title=title, name=name, check='authored size'):
                self.assertEqual(self.run_pane(title=title, index=index, name=name, kind=1, width=3840.0, height=2160.0, count=count)[0], 1.0)
        # P_TapestryMask_00: origin at its bottom right corner (2040, -1080); it grows about its centre, so its bottom edge moves down by the extra half-height.
        for oh, want in ((1200, 10 / 9), (1344, 1344 / 1080), (1440, 4 / 3), (1080, 1.0), (0, 1.0)):
            with self.subTest(name='P_TapestryMask_00', oh=oh):
                sy, t, _ = self.run_pane(title=b'ChallengeMenu_01', index=3, name=b'P_TapestryMask_00', kind=1, width=4080.0, height=2160.0,
                                         tx=2040.0, ty=-1080.0, count=22, oh=oh)
                self.assertAlmostEqual(sy, want, places=5)
                self.assertAlmostEqual(t[0], 2040.0, places=3)
                self.assertAlmostEqual(t[1], -1080.0 * want, places=2)
        self.assertEqual(self.run_pane(title=b'ChallengeMenu_01', index=3, name=b'P_TapestryMask_01', kind=1, width=4080.0, height=2160.0,
                                       tx=2040.0, ty=-1080.0, count=22)[1][1], -1080.0)


@unittest.skipIf(uc is None, 'optional ARM64 execution dependency: unicorn')
class ProjectionFields(Arm64ScreenShape):
    def set_fovy(self, proj, fovy, aspect):
        # sead's setFovy and its inlined copies write the angle, sin, cos and tan of its half together
        h = fovy / 2
        self.u.mem_write(proj + 0xa0, struct.pack('<5f', fovy, math.sin(h), math.cos(h), math.tan(h), aspect))
        return struct.unpack('<5f', self.u.mem_read(proj + 0xa0, 20))

    def reset(self):
        # the spinlock (+0x3fc) and 64 move-to-front LRU per-view slots (+0x400..+0x7ff)
        self.u.mem_write(self.state + 0x3fc, b'\0' * 0x404)

    def update(self, key, *, oh=1200, tol=0.01, sp=None, proj=None):
        proj = self.frame + 0x200 if proj is None else proj
        r = 1920.0 / oh if oh else 0.0
        k = (16.0 / 9.0) / r if oh else 0.0
        self.u.mem_write(self.state + 0x48, struct.pack('<I', oh))
        self.u.mem_write(self.state + 0x58, struct.pack('<3f', r, k, tol))
        off, reg, loads = {'perspective proj': (0x000, 'X0', ('S0', 'S1')),
                           'camera update': (0xf6c, 'X2', ('S0', 'S1')),
                           'device proj': (0x098, 'X0', ('S0', 'S3'))}[key]
        self.u.reg_write(getattr(self.arm, 'UC_ARM64_REG_' + reg), proj)
        self.u.reg_write(self.arm.UC_ARM64_REG_SP, self.frame + 0xf00 if sp is None else sp)
        site = self.base + FUNCTIONS[key] + off
        self.u.emu_start(site, site + 4, count=2000)
        self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_PC), site + 4)
        self.assertEqual(struct.unpack('<I', self.u.mem_read(self.state + 0x3fc, 4))[0], 0)
        stored = struct.unpack('<5f', self.u.mem_read(proj + 0xa0, 20))
        loaded = tuple(struct.unpack('<f', struct.pack('<I', self.u.reg_read(getattr(self.arm, 'UC_ARM64_REG_' + r)) & 0xffffffff))[0] for r in loads)
        if not math.isnan(stored[4]):
            self.assertEqual(loaded, (stored[3], stored[4]))
        return stored

    def test_vert_plus_updates_all_five_fields_across_sites_ratios_and_fov_ranges(self):
        proj = self.frame + 0x200
        # Covers 16:10 (1200), iPhone Duo 1.43 (1344), 4:3 (1440) and all three Cephes atanf ranges (low, mid, high).
        for oh in (1200, 1344, 1440):
            r = 1920.0 / oh
            k = (16.0 / 9.0) / r
            for deg in (25.0, 50.0, 95.0, 130.0):
                fovy = math.radians(deg)
                exp_tan = math.tan(fovy / 2) * k
                exp_h = math.atan(exp_tan)
                exp = (2 * exp_h, math.sin(exp_h), math.cos(exp_h), exp_tan, r)
                for key in ('perspective proj', 'camera update', 'device proj'):
                    with self.subTest(oh=oh, deg=deg, key=key):
                        self.reset()
                        self.set_fovy(proj, fovy, 16.0 / 9.0)
                        stored = self.update(key, oh=oh)
                        for got, want in zip(stored, exp):
                            self.assertAlmostEqual(got, want, places=5)
                        # Horizontal half-tangent tan(fovy'/2) * r matches the original 16:9 framing.
                        self.assertAlmostEqual(math.tan(stored[0] / 2) * stored[4], math.tan(fovy / 2) * (16.0 / 9.0), places=5)
                        # A later update on the same projection leaves all fields intact.
                        self.assertEqual(self.update(key, oh=oh), stored)

    def test_copied_widened_fovy_does_not_double_widen(self):
        proj = self.frame + 0x200
        self.set_fovy(proj, math.radians(50.0), 16.0 / 9.0)
        widened = self.update('camera update', oh=1440)
        # Simulate another view copying the widened fovy into a fresh 16:9 projection.
        self.set_fovy(proj, widened[0], 16.0 / 9.0)
        second = self.update('device proj', oh=1440)
        self.assertEqual(second[0], widened[0])
        self.assertAlmostEqual(second[3], widened[3], places=5)
        self.assertAlmostEqual(second[4], 1920.0 / 1440, places=6)

    def test_angle_set_again_at_the_screen_ratio_is_widened(self):
        # sead's setFovy writes the angle, not the aspect: after the first update the view is at r, and a new angle the game sets
        # (a camera zoom) must be widened too, not drawn as the game's 16:9 angle at r
        proj = self.frame + 0x200
        k = (16.0 / 9.0) / 1.6
        self.reset()
        self.set_fovy(proj, math.radians(50.0), 16.0 / 9.0)
        self.update('camera update')
        for deg in (48.0, 46.0, 50.0, 30.0):
            with self.subTest(deg=deg):
                self.set_fovy(proj, math.radians(deg), 1.6)
                stored = self.update('perspective proj')
                self.assertAlmostEqual(stored[3], math.tan(math.radians(deg) / 2) * k, places=6)
                self.assertAlmostEqual(stored[4], 1.6, places=6)
                # and stays so on the next update
                self.assertEqual(self.update('perspective proj'), stored)

    def test_widened_view_stays_widened_while_other_views_update(self):
        # many other views updating new angles must not make a widened view's angle look new: the game resets its aspect to 16:9
        # and keeps the widened angle, which is not widened again
        first, k = self.frame + 0x200, (16.0 / 9.0) / 1.6
        self.reset()
        self.set_fovy(first, math.radians(50.0), 16.0 / 9.0)
        widened = self.update('camera update', proj=first)
        for i in range(200):
            other = self.frame + 0x400 + (i % 8) * 0xc0
            self.set_fovy(other, math.radians(30.0 + i * 0.1), 16.0 / 9.0)
            self.update('device proj', proj=other)
        self.u.mem_write(first + 0xb0, struct.pack('<f', 16.0 / 9.0))
        again = self.update('perspective proj', proj=first)
        self.assertEqual(again[:4], widened[:4])
        self.assertAlmostEqual(math.tan(again[0] / 2), math.tan(math.radians(25.0)) * k, places=6)

    def test_copy_of_a_widened_view_at_the_screen_ratio_is_left_alone(self):
        first, copy = self.frame + 0x200, self.frame + 0x400
        self.reset()
        self.set_fovy(first, math.radians(50.0), 16.0 / 9.0)
        widened = self.update('camera update', proj=first)
        self.u.mem_write(copy + 0xa0, struct.pack('<5f', *widened))
        self.assertEqual(self.update('device proj', proj=copy), widened)
        # a view of the screen's own shape the helper never widened is left alone too
        own = self.set_fovy(copy, 0.9, 1.6)
        self.assertEqual(self.update('device proj', proj=copy), own)

    def test_active_view_survives_more_than_64_transient_views(self):
        # LRU eviction keeps an active camera hot while >64 distinct transient views churn through the table.
        main_view, k = self.frame + 0x200, (16.0 / 9.0) / 1.6
        self.u.mem_map(0xc000000, 0x10000)
        self.reset()
        self.set_fovy(main_view, math.radians(50.0), 16.0 / 9.0)
        widened = self.update('camera update', proj=main_view)
        for i in range(100):
            transient = 0xc000000 + i * 0xc0
            self.set_fovy(transient, math.radians(35.0 + (i % 20) * 0.5), 16.0 / 9.0)
            self.update('device proj', proj=transient)
            # Active camera updates each frame, keeping its slot hot.
            self.assertEqual(self.update('camera update', proj=main_view), widened)
        # After 100 distinct transient views, setFovy on main_view at r must still widen.
        self.set_fovy(main_view, math.radians(40.0), 1.6)
        zoomed = self.update('perspective proj', proj=main_view)
        self.assertAlmostEqual(zoomed[3], math.tan(math.radians(20.0)) * k, places=6)
        self.assertAlmostEqual(zoomed[4], 1.6, places=6)

    def test_fov_off_sets_aspect_only_hor_minus(self):
        proj = self.frame + 0x200
        for key in ('perspective proj', 'camera update', 'device proj'):
            with self.subTest(key=key):
                game = self.set_fovy(proj, 0.8, 16.0 / 9.0)
                stored = self.update(key, oh=1200, tol=-1.0)
                self.assertEqual(stored[:4], game[:4])
                self.assertAlmostEqual(stored[4], 1.6, places=6)

    def test_shape_off_and_non_16_9_and_nan_bypass_stack(self):
        proj = self.frame + 0x200
        game = self.set_fovy(proj, 0.8, 16.0 / 9.0)
        self.assertEqual(self.update('perspective proj', oh=0, sp=0), game)
        sq = self.set_fovy(proj, 0.8, 1.0)
        self.assertEqual(self.update('perspective proj', oh=1440, sp=0), sq)
        self.set_fovy(proj, 0.8, float('nan'))
        nan_out = self.update('perspective proj', oh=1440, sp=0)
        self.assertTrue(math.isnan(nan_out[4]))

    def test_preserves_caller_registers(self):
        proj = self.frame + 0x200
        for key, base_reg in (('perspective proj', 'X0'), ('camera update', 'X2'), ('device proj', 'X0')):
            with self.subTest(key=key):
                self.reset()
                self.set_fovy(proj, 0.8, 16.0 / 9.0)
                gprs = [f'X{i}' for i in range(31) if i not in (16, 17) and f'X{i}' != base_reg]
                sentinels = {r: 0x1122334455660000 + i for i, r in enumerate(gprs)}
                for r, v in sentinels.items():
                    self.u.reg_write(getattr(self.arm, 'UC_ARM64_REG_' + r), v)
                q_sentinels = {f'Q{i}': ((0xaa00 + i) << 64) | (0xbb00 + i) for i in range(6, 32)}
                for r, v in q_sentinels.items():
                    self.u.reg_write(getattr(self.arm, 'UC_ARM64_REG_' + r), v)
                self.update(key, oh=1440)
                for r, v in sentinels.items():
                    self.assertEqual(self.u.reg_read(getattr(self.arm, 'UC_ARM64_REG_' + r)), v, r)
                for r, v in q_sentinels.items():
                    self.assertEqual(self.u.reg_read(getattr(self.arm, 'UC_ARM64_REG_' + r)), v, r)


@unittest.skipUnless(platform.system() == 'Darwin' and platform.machine() == 'arm64' and shutil.which('clang'), 'needs macOS arm64 and clang')
class NativeArm64Helpers(unittest.TestCase):
    def test_proj_apply_and_shape_anchor_execute_natively(self):
        proj_words = '\n'.join(f'    .long 0x{w:08x}' for w in patch.proj_apply_body)
        anchor_words = '\n'.join(
            f'    .long 0x{int.from_bytes(bytes.fromhex(patch._shape_anchor[i:i + 8]), "little"):08x}'
            for i in range(0, len(patch._shape_anchor), 8)
        )
        asm_src = f'''.text
.p2align 2
.globl _call_proj_apply
// void call_proj_apply(void *proj, void *state)
_call_proj_apply:
    stp x29, x30, [sp, #-16]!
    mov x8, x0
    mov x16, x1
    bl _proj_apply_stub
    ldp x29, x30, [sp], #16
    ret
_proj_apply_stub:
{proj_words}

.p2align 2
.globl _call_shape_anchor
// void call_shape_anchor(const void *pane, float *m, const void *st)
_call_shape_anchor:
{anchor_words}
'''
        c_src = r'''
#include <assert.h>
#include <math.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

extern void call_proj_apply(void *proj, void *state);
extern void call_shape_anchor(const void *pane, float *m, const void *st);

struct proj_obj {
    uint8_t pad[0xa0];
    float fovy, s, c, t, aspect;
    uint8_t tail[0x10];
};

static void set_fovy(struct proj_obj *p, float fovy, float aspect) {
    float h = 0.5f * fovy;
    p->fovy = fovy; p->s = sinf(h); p->c = cosf(h); p->t = tanf(h); p->aspect = aspect;
}

static void init_state(uint8_t *st, uint32_t oh, float tol) {
    memset(st, 0, 0x1000);
    memcpy(st + 0x48, &oh, 4);
    float r = oh ? 1920.0f / (float)oh : 0.0f;
    float k = oh ? (16.0f / 9.0f) / r : 1.0f;
    memcpy(st + 0x58, &r, 4);
    memcpy(st + 0x5c, &k, 4);
    memcpy(st + 0x60, &tol, 4);
}

static int approx(float a, float b, float eps) { return fabsf(a - b) <= eps; }

static void test_proj_apply(void) {
    _Alignas(16) static uint8_t st[0x1000];
    static struct proj_obj p, copy, transients[100];

    // 1. Vert+ across 16:10, 1.43, 4:3 and all three Cephes atanf ranges, plus zero-write MRU steady-state hit.
    const uint32_t ohs[] = {1200, 1344, 1440};
    const float degs[] = {25.0f, 50.0f, 95.0f, 130.0f};
    for (int oi = 0; oi < 3; oi++) {
        uint32_t oh = ohs[oi];
        float r = 1920.0f / (float)oh, k = (16.0f / 9.0f) / r;
        for (int di = 0; di < 4; di++) {
            init_state(st, oh, 0.01f);
            float fovy = degs[di] * (float)(M_PI / 180.0);
            set_fovy(&p, fovy, 16.0f / 9.0f);
            call_proj_apply(&p, st);
            float exp_t = tanf(0.5f * fovy) * k;
            float exp_h = atanf(exp_t);
            assert(approx(p.fovy, 2.0f * exp_h, 1e-5f));
            assert(approx(p.s, sinf(exp_h), 1e-5f));
            assert(approx(p.c, cosf(exp_h), 1e-5f));
            assert(approx(p.t, exp_t, 1e-5f));
            assert(approx(p.aspect, r, 1e-6f));
            // MRU steady-state hit leaves both projection and table untouched.
            uint8_t snap[0x400];
            memcpy(snap, st + 0x400, sizeof snap);
            struct proj_obj before = p;
            call_proj_apply(&p, st);
            assert(memcmp(&p, &before, sizeof p) == 0);
            assert(memcmp(st + 0x400, snap, sizeof snap) == 0);
        }
    }

    // 2. setFovy called again on a view already at r widens the new angle.
    init_state(st, 1200, 0.01f);
    float k1610 = (16.0f / 9.0f) / 1.6f;
    set_fovy(&p, 50.0f * (float)(M_PI / 180.0), 16.0f / 9.0f);
    call_proj_apply(&p, st);
    const float zooms[] = {48.0f, 46.0f, 50.0f, 30.0f};
    for (int i = 0; i < 4; i++) {
        set_fovy(&p, zooms[i] * (float)(M_PI / 180.0), 1.6f);
        call_proj_apply(&p, st);
        assert(approx(p.t, tanf(0.5f * zooms[i] * (float)(M_PI / 180.0)) * k1610, 1e-5f));
        assert(approx(p.aspect, 1.6f, 1e-6f));
        struct proj_obj prev = p;
        call_proj_apply(&p, st);
        assert(memcmp(&p, &prev, sizeof p) == 0);
    }

    // 3. Active view survives >64 distinct transient views (LRU eviction keeps active views hot).
    init_state(st, 1200, 0.01f);
    set_fovy(&p, 50.0f * (float)(M_PI / 180.0), 16.0f / 9.0f);
    call_proj_apply(&p, st);
    struct proj_obj widened = p;
    for (int i = 0; i < 100; i++) {
        set_fovy(&transients[i], (35.0f + (float)(i % 20) * 0.5f) * (float)(M_PI / 180.0), 16.0f / 9.0f);
        call_proj_apply(&transients[i], st);
        call_proj_apply(&p, st);
        assert(memcmp(&p, &widened, sizeof p) == 0);
    }
    set_fovy(&p, 40.0f * (float)(M_PI / 180.0), 1.6f);
    call_proj_apply(&p, st);
    assert(approx(p.t, tanf(20.0f * (float)(M_PI / 180.0)) * k1610, 1e-5f));

    // 4. Copied widened fovy into a fresh 16:9 view does not double-widen.
    init_state(st, 1440, 0.01f);
    set_fovy(&p, 50.0f * (float)(M_PI / 180.0), 16.0f / 9.0f);
    call_proj_apply(&p, st);
    set_fovy(&copy, p.fovy, 16.0f / 9.0f);
    call_proj_apply(&copy, st);
    assert(copy.fovy == p.fovy);
    assert(approx(copy.t, p.t, 1e-5f));
    assert(approx(copy.aspect, 1920.0f / 1440.0f, 1e-6f));

    // 5. Untracked view at r (struct copy or born at r) is left alone.
    init_state(st, 1200, 0.01f);
    set_fovy(&p, 50.0f * (float)(M_PI / 180.0), 16.0f / 9.0f);
    call_proj_apply(&p, st);
    copy = p;
    call_proj_apply(&copy, st);
    assert(memcmp(&copy, &p, sizeof copy) == 0);
    set_fovy(&copy, 0.9f, 1.6f);
    struct proj_obj own = copy;
    call_proj_apply(&copy, st);
    assert(memcmp(&copy, &own, sizeof copy) == 0);

    // 6. Zero fovy with positive tan does not falsely match an empty slot.
    init_state(st, 1200, 0.01f);
    memset(&p, 0, sizeof p);
    p.fovy = 0.0f; p.t = tanf(25.0f * (float)(M_PI / 180.0)); p.aspect = 16.0f / 9.0f;
    call_proj_apply(&p, st);
    assert(approx(p.t, tanf(25.0f * (float)(M_PI / 180.0)) * k1610, 1e-5f));

    // 7. DM_SCREEN_FOV=off (tol < 0) sets aspect only (Hor-).
    init_state(st, 1200, -1.0f);
    set_fovy(&p, 0.8f, 16.0f / 9.0f);
    struct proj_obj hor = p;
    call_proj_apply(&p, st);
    assert(p.fovy == hor.fovy && p.s == hor.s && p.c == hor.c && p.t == hor.t);
    assert(approx(p.aspect, 1.6f, 1e-6f));
    uint32_t lock = 1;
    memcpy(&lock, st + 0x3fc, 4);
    assert(lock == 0);
}

struct race_ctx {
    uint8_t *st;
    struct proj_obj *other;
    _Atomic int stop;
};

static void *race_other_worker(void *arg) {
    struct race_ctx *ctx = (struct race_ctx *)arg;
    int i = 0;
    while (!atomic_load_explicit(&ctx->stop, memory_order_relaxed)) {
        float deg = 35.0f + (float)(i++ & 63) * 0.25f;
        set_fovy(ctx->other, deg * (float)(M_PI / 180.0), 16.0f / 9.0f);
        call_proj_apply(ctx->other, ctx->st);
    }
    return NULL;
}

struct shared_race_ctx {
    uint8_t *st;
    struct proj_obj *shared;
    _Atomic int epoch;
    _Atomic int done;
    _Atomic int stop;
};

static void *race_shared_worker(void *arg) {
    struct shared_race_ctx *ctx = (struct shared_race_ctx *)arg;
    int seen = 0;
    while (!atomic_load_explicit(&ctx->stop, memory_order_acquire)) {
        int e = atomic_load_explicit(&ctx->epoch, memory_order_acquire);
        if (e == seen) continue;
        seen = e;
        call_proj_apply(ctx->shared, ctx->st);
        atomic_store_explicit(&ctx->done, e, memory_order_release);
    }
    return NULL;
}

static void test_proj_apply_concurrent(void) {
    _Alignas(16) static uint8_t st[0x1000];
    static struct proj_obj cam_main, cam_other, shared;
    uint32_t oh = 1344;
    float r = 1920.0f / (float)oh, k = (16.0f / 9.0f) / r;

    // 8a. Distinct views updated concurrently must never corrupt slot[0] and double-widen cam_main (issue #3827).
    init_state(st, oh, 0.01f);
    float base_fovy = 50.0f * (float)(M_PI / 180.0);
    float exp_t = tanf(0.5f * base_fovy) * k;
    struct race_ctx rctx = { .st = st, .other = &cam_other, .stop = 0 };
    pthread_t th;
    assert(pthread_create(&th, NULL, race_other_worker, &rctx) == 0);
    for (int i = 0; i < 200000; i++) {
        set_fovy(&cam_main, base_fovy, 16.0f / 9.0f);
        call_proj_apply(&cam_main, st);
        call_proj_apply(&cam_main, st);
        assert(approx(cam_main.t, exp_t, 1e-5f));
        assert(approx(cam_main.aspect, r, 1e-6f));
    }
    atomic_store_explicit(&rctx.stop, 1, memory_order_relaxed);
    assert(pthread_join(th, NULL) == 0);
    uint32_t lock = 1;
    memcpy(&lock, st + 0x3fc, 4);
    assert(lock == 0);

    // 8b. Two threads racing on the same freshly-dirtied projection must widen it once, never twice.
    init_state(st, oh, 0.01f);
    struct shared_race_ctx sctx = { .st = st, .shared = &shared, .epoch = 0, .done = 0, .stop = 0 };
    assert(pthread_create(&th, NULL, race_shared_worker, &sctx) == 0);
    for (int i = 1; i <= 50000; i++) {
        float deg = 40.0f + (float)(i & 31) * 0.5f;
        float fovy = deg * (float)(M_PI / 180.0);
        float want_t = tanf(0.5f * fovy) * k;
        set_fovy(&shared, fovy, 16.0f / 9.0f);
        atomic_store_explicit(&sctx.epoch, i, memory_order_release);
        call_proj_apply(&shared, st);
        while (atomic_load_explicit(&sctx.done, memory_order_acquire) != i) {}
        assert(approx(shared.t, want_t, 1e-5f));
        assert(approx(shared.aspect, r, 1e-6f));
    }
    atomic_store_explicit(&sctx.stop, 1, memory_order_release);
    assert(pthread_join(th, NULL) == 0);
    memcpy(&lock, st + 0x3fc, 4);
    assert(lock == 0);
}

static void run_anchor(const char *title, uint32_t count, uint32_t idx, const char *name,
                       uint32_t kind, float w, float h, float tx, float ty, uint32_t oh,
                       float *out_sy, float *out_tx, float *out_ty) {
    _Alignas(16) static uint8_t st[0x1000], lay[0x200], res[0x80], rec[0x60];
    static uint8_t nodes[32 * 0xb0];
    static const char *names[32];
    static const uint8_t *recs[32];
    memset(st, 0, sizeof st); memset(lay, 0, sizeof lay); memset(res, 0, sizeof res);
    memset(rec, 0, sizeof rec); memset(nodes, 0, sizeof nodes);
    init_state(st, oh, 0.01f);
    uint8_t *pane = nodes + idx * 0xb0;
    uint64_t lay_p = (uint64_t)lay, res_p = (uint64_t)res, nodes_p = (uint64_t)nodes;
    uint64_t title_p = (uint64_t)title, names_p = (uint64_t)names, recs_p = (uint64_t)recs;
    uint32_t magic = 0x004c4955u, live_flags = kind << 22, auth_flags = kind << 7;
    uint16_t cnt16 = (uint16_t)count;
    memcpy(pane + 0x18, &lay_p, 8);
    memcpy(pane + 0xa8, &live_flags, 4);
    memcpy(pane + 0x58, &w, 4); memcpy(pane + 0x5c, &h, 4);
    memcpy(lay + 0x10, &res_p, 8); memcpy(lay + 0x100, &nodes_p, 8); memcpy(lay + 0x13c, &cnt16, 2);
    memcpy(res + 0x00, &magic, 4); memcpy(res + 0x18, &title_p, 8);
    memcpy(res + 0x20, &names_p, 8); memcpy(res + 0x28, &recs_p, 8); memcpy(res + 0x38, &count, 4);
    names[idx] = name; recs[idx] = rec;
    memcpy(rec + 0x2c, &w, 4); memcpy(rec + 0x30, &h, 4); memcpy(rec + 0x38, &auth_flags, 4);
    float m[16] = {1, 0, 0, 0,  0, 1, 0, 0,  0, 0, 1, 0,  tx, ty, 0, 1};
    call_shape_anchor(pane, m, st);
    *out_sy = m[5]; *out_tx = m[12]; *out_ty = m[13];
}

static void test_shape_anchor(void) {
    struct { const char *title; uint32_t count, idx; const char *name; } centered[] = {
        {"ChallengeMenu_01", 22, 5, "P_ChangeFade_00"},
        {"ChallengeMenu_01", 22, 16, "P_NotOpen_00"},
        {"ChallengeMenu_01", 22, 19, "W_Vignette_00"},
        {"ChallengeMenu_01", 22, 20, "W_Vignette_01"},
        {"ImportantMenu_01", 31, 3, "P_NotOpen_00"},
        {"ImportantMenu_01", 31, 6, "W_Window_00"},
        {"ImportantMenu_01", 31, 24, "P_Overlay_00"},
    };
    const uint32_t ohs[] = {1200, 1344, 1440, 1080, 0};
    const float wants[] = {10.0f / 9.0f, 1344.0f / 1080.0f, 4.0f / 3.0f, 1.0f, 1.0f};
    float sy, tx, ty;
    for (int i = 0; i < 7; i++) {
        for (int j = 0; j < 5; j++) {
            run_anchor(centered[i].title, centered[i].count, centered[i].idx, centered[i].name,
                       1, 4080.0f, 2160.0f, 0.0f, 0.0f, ohs[j], &sy, &tx, &ty);
            assert(approx(sy, wants[j], 1e-5f) && ty == 0.0f);
        }
        run_anchor(centered[i].title, centered[i].count, centered[i].idx, centered[i].name,
                   1, 3840.0f, 2160.0f, 0.0f, 0.0f, 1200, &sy, &tx, &ty);
        assert(sy == 1.0f);
    }
    for (int j = 0; j < 5; j++) {
        run_anchor("ChallengeMenu_01", 22, 3, "P_TapestryMask_00",
                   1, 4080.0f, 2160.0f, 2040.0f, -1080.0f, ohs[j], &sy, &tx, &ty);
        assert(approx(sy, wants[j], 1e-5f));
        assert(approx(tx, 2040.0f, 1e-3f));
        assert(approx(ty, -1080.0f * wants[j], 1e-2f));
    }
    run_anchor("ChallengeMenu_01", 22, 3, "P_TapestryMask_01",
               1, 4080.0f, 2160.0f, 2040.0f, -1080.0f, 1200, &sy, &tx, &ty);
    assert(sy == 1.0f && ty == -1080.0f);
}

int main(void) {
    test_proj_apply();
    test_proj_apply_concurrent();
    test_shape_anchor();
    puts("OK");
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / 'stub.s').write_text(asm_src)
            (t / 'main.c').write_text(c_src)
            exe = t / 'test_screen_shape'
            subprocess.check_call(['clang', '-O2', '-pthread', str(t / 'stub.s'), str(t / 'main.c'), '-lm', '-o', str(exe)])
            out = subprocess.check_output([str(exe)], text=True)
            self.assertEqual(out.strip(), 'OK')


if __name__ == '__main__':
    unittest.main()
