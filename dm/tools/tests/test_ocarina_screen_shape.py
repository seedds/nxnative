"""Execute Ocarina of Time's screen-shape stub for the movie's viewport on ARM64, without game files: the title screen's background and the opening are a 16:9
movie drawn into the whole frame, so on a taller screen the stub keeps its viewport 16:9 about the centre, and leaves it alone at 16:9 or with the shape off.

Optional dependency: unicorn. On macOS its JIT needs execution outside the sandbox.
"""
import importlib
import importlib.util
import math
from pathlib import Path
import struct
import sys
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
        self.assertEqual(len(sites), 23)   # frame step, DRS, two render-scale hooks, and 19 aspect hooks
        self.assertEqual(capabilities, {'DYNAMIC_RESOLUTION', 'FRAME_STEP_120', 'SCREEN_ASPECT'})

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
                self.assertEqual(capabilities, {'FRAME_STEP_120', 'SCREEN_ASPECT'})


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
    def run_viewport(self, oh, rect):
        self.u.mem_write(self.state + 0x48, struct.pack('<I', oh))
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
class FullScreenCapture(Arm64ScreenShape):
    def run_capture(self, *, title=b'ShortCutBG_00', index=3, name=b'C_CaptureBG_00', kind=5, height=2160.0, width=3840.0, oh=1200, sy=1.0, ty=0.0, tx=0.0, tz=0.0, count=8):
        # A synthetic pane array with one indexed pane (up to 128 nodes); its global matrix rides in q0-q3 (columns), the Y column in q1.
        area = 0xb000000
        if not hasattr(self, 'pane_area'):
            self.u.mem_map(area, 0x8000); self.pane_area = area
        layout, res, nodes = area, area + 0x180, area + 0x1000
        records, names, record = area + 0x200, area + 0x600, area + 0xc00
        pane = nodes + index * 0xb0
        t, node_name = area + 0xd00, area + 0xd40
        for addr, fmt, value in (
            (self.state + 0x48, 'I', oh), (self.state + 0x5c, 'f', (16 / 9) / (1920 / oh) if oh else 1.0),
            (pane + 0x18, 'Q', layout), (pane + 0xa8, 'I', kind << 22),
            (layout + 0x10, 'Q', res), (layout + 0x100, 'Q', nodes), (layout + 0x13c, 'H', count),
            (res, 'I', 0x004c4955), (res + 0x18, 'Q', t), (res + 0x20, 'Q', names), (res + 0x28, 'Q', records), (res + 0x38, 'I', count),
            (records + index * 8, 'Q', record), (names + index * 8, 'Q', node_name),
            (record + 0x38, 'I', kind << 7), (record + 0x30, 'f', height), (record + 0x2c, 'f', width),
        ):
            self.u.mem_write(addr, struct.pack('<' + fmt, value))
        self.u.mem_write(t, title + b'\0')
        self.u.mem_write(node_name, name + b'\0')
        q = lambda *f: int.from_bytes(struct.pack('<4f', *f), 'little')
        self.u.reg_write(self.arm.UC_ARM64_REG_Q0, q(1.0, 0, 0, 0))
        self.u.reg_write(self.arm.UC_ARM64_REG_Q1, q(0, sy, 0, 0))
        self.u.reg_write(self.arm.UC_ARM64_REG_Q2, q(0, 0, 1.0, 0))
        self.u.reg_write(self.arm.UC_ARM64_REG_Q3, q(tx, ty, tz, 0))
        self.u.reg_write(self.arm.UC_ARM64_REG_X19, pane)
        self.u.reg_write(self.arm.UC_ARM64_REG_SP, self.frame + 0xf00)
        site = self.base + FUNCTIONS['pane global matrix'] + 0x3b0
        self.u.emu_start(site, site + 4, count=2000)
        self.assertEqual(self.u.reg_read(self.arm.UC_ARM64_REG_PC), site + 4)
        y = struct.unpack('<4f', self.u.reg_read(self.arm.UC_ARM64_REG_Q1).to_bytes(16, 'little'))
        self.translation = struct.unpack('<4f', self.u.reg_read(self.arm.UC_ARM64_REG_Q3).to_bytes(16, 'little'))[:3]
        self.translation_y = self.translation[1]
        return y[1]

    def test_item_select_capture_takes_the_screen_height(self):
        self.assertAlmostEqual(self.run_capture(), 10 / 9, places=5)                                                    # 16:10: (16/9) / 1.6
        self.assertAlmostEqual(self.run_capture(oh=1440), 4 / 3, places=5)                                              # 4:3
        self.assertAlmostEqual(self.run_capture(index=2, name=b'C_CaptureClearBG_00'), 10 / 9, places=5)
        for title, index in ((b'MenuBG_00', 2), (b'SystemBG_00', 3), (b'MessageLog_01', 1), (b'TitleMenuBG_00', 3), (b'StaffRollEnd_00', 2)):
            with self.subTest(title=title):
                self.assertAlmostEqual(self.run_capture(title=title, index=index, name=b'C_Capture_00'), 10 / 9, places=5)

    def test_other_panes_and_16_9_stay(self):
        self.assertEqual(self.run_capture(oh=0), 1.0)                       # shape off
        self.assertEqual(self.run_capture(oh=1080), 1.0)                    # 16:9
        self.assertEqual(self.run_capture(name=b'C_Other_00'), 1.0)         # another name at the index
        self.assertEqual(self.run_capture(kind=1), 1.0)                     # a picture, not a capture
        self.assertEqual(self.run_capture(height=2000.0), 1.0)              # another authored size
        self.assertEqual(self.run_capture(title=b'ShortCut_01'), 1.0)       # another layout

    def test_item_select_shade_moves_to_the_bottom_edge(self):
        # ShortCut_01's P_Bg_00 (3840x1362, its origin at its bottom edge, y -1080) moves down by the extra half-height, unscaled
        shade = dict(title=b'ShortCut_01', index=1, name=b'P_Bg_00', kind=1, height=1362.0, ty=-1080.0)
        for oh, y in ((1200, -1200.0), (1440, -1440.0), (1080, -1080.0), (0, -1080.0)):
            with self.subTest(oh=oh):
                self.assertEqual(self.run_capture(oh=oh, **shade), 1.0)
                self.assertAlmostEqual(self.translation_y, y, places=3)
        self.run_capture(**dict(shade, height=1360.0)); self.assertEqual(self.translation_y, -1080.0)   # another authored size
        self.run_capture(**dict(shade, name=b'P_Other_00')); self.assertEqual(self.translation_y, -1080.0)

    def test_item_select_back_prompt_moves_to_the_bottom_edge(self):
        # ShortCut_01's Pa_Guide_02 (parts, 200x200, at (1795, -1017)) moves down by the extra half-height
        guide = dict(title=b'ShortCut_01', index=5, name=b'Pa_Guide_02', kind=6, height=200.0, width=200.0, tx=1795.0, ty=-1017.0)
        for oh, y in ((1200, -1137.0), (1440, -1377.0), (1080, -1017.0), (0, -1017.0)):
            with self.subTest(oh=oh):
                self.run_capture(oh=oh, **guide)
                self.assertAlmostEqual(self.translation_y, y, places=3)
        self.run_capture(**dict(guide, kind=1)); self.assertEqual(self.translation_y, -1017.0)               # another class
        self.run_capture(**dict(guide, name=b'Pa_Guide_01')); self.assertEqual(self.translation_y, -1017.0)  # another name at the index

    def test_loading_icon_moves_to_the_bottom_edge(self):
        # LoadingFade_00's N_IconIn_00 (1778, -936), a HUD chain past the edge region: down by the extra half-height, marked moved; its centred fade stays
        icon = dict(title=b'LoadingFade_00', index=3, name=b'N_IconIn_00', kind=0, height=0.0, width=0.0, tx=1778.0, ty=-936.0)
        for oh, y in ((1200, -1056.0), (1440, -1296.0), (1080, -936.0), (0, -936.0)):
            with self.subTest(oh=oh):
                self.run_capture(oh=oh, **icon)
                self.assertAlmostEqual(self.translation_y, y, places=3)
        self.assertEqual(self.translation[2], 0.0)                                                           # shape off (the last run): no mark
        self.run_capture(**icon); self.assertAlmostEqual(self.translation[2], -5 / 1024, places=6)
        self.run_capture(**dict(icon, index=2, name=b'P_Fade_00', kind=1, tx=0.0, ty=0.0)); self.assertEqual(self.translation_y, 0.0)
        self.run_capture(**dict(icon, title=b'LoadingOther_00')); self.assertEqual(self.translation_y, -936.0)   # a layout not on the HUD list

    def test_dungeon_minimap_icons_move_with_the_minimap(self):
        # MapMenu_00 node 86 (N_PatternDungeonMini_01): in a dungeon the game places it at the minimap, (1536, -690), under the map page's node 81,
        # so it arrives with the menu mark (-3/1024); it moves down with the minimap and is marked moved (-5/1024)
        icons = dict(title=b'MapMenu_00', index=86, name=b'N_PatternDungeonMini_01', kind=0, height=0.0, width=0.0, count=102, tx=1536.0, ty=-690.0,
                     tz=-3 / 1024)
        for oh, y, z in ((1200, -810.0, -5 / 1024), (1440, -1050.0, -5 / 1024), (1080, -690.0, -3 / 1024), (0, -690.0, -3 / 1024)):
            with self.subTest(oh=oh):
                self.run_capture(oh=oh, **icons)
                self.assertAlmostEqual(self.translation[0], 1536.0, places=3)
                self.assertAlmostEqual(self.translation_y, y, places=3)
                self.assertAlmostEqual(self.translation[2], z, places=6)
        self.run_capture(**dict(icons, tx=0.0, ty=0.0)); self.assertEqual(self.translation_y, 0.0)          # on the map page, at the centre
        self.run_capture(**dict(icons, tz=-5 / 1024)); self.assertEqual(self.translation_y, -690.0)       # already moved with a parent
        self.run_capture(**dict(icons, name=b'N_PatternDungeon_01')); self.assertEqual(self.translation_y, -690.0)   # another name at the index
        self.run_capture(**dict(icons, index=82, name=b'N_MapIcon_00')); self.assertAlmostEqual(self.translation_y, -810.0, places=3)   # node 82 on the field


@unittest.skipIf(uc is None, 'optional ARM64 execution dependency: unicorn')
class ProjectionFields(Arm64ScreenShape):
    def set_fovy(self, proj, fovy, aspect):
        # sead's setFovy and its inlined copies write the angle, sin, cos and tan of its half together
        h = fovy / 2
        self.u.mem_write(proj + 0xa0, struct.pack('<5f', fovy, math.sin(h), math.cos(h), math.tan(h), aspect))
        return struct.unpack('<5f', self.u.mem_read(proj + 0xa0, 20))

    def update(self, key, *, oh=1200, tol=0.01, sp=None):
        proj = self.frame + 0x200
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
                        self.u.mem_write(self.state + 0x2fc, b'\0' * 0x104)
                        self.set_fovy(proj, fovy, 16.0 / 9.0)
                        stored = self.update(key, oh=oh)
                        for got, want in zip(stored, exp):
                            self.assertAlmostEqual(got, want, places=5)
                        # Horizontal half-tangent tan(fovy'/2) * r matches the original 16:9 framing.
                        self.assertAlmostEqual(math.tan(stored[0] / 2) * stored[4], math.tan(fovy / 2) * (16.0 / 9.0), places=5)
                        # A later update on the same projection leaves all fields intact without using the stack.
                        self.assertEqual(self.update(key, oh=oh, sp=0), stored)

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
                self.u.mem_write(self.state + 0x2fc, b'\0' * 0x104)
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


if __name__ == '__main__':
    unittest.main()
