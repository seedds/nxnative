"""Offer the resolution control only when the rewritten build supports it, and the game's upscaler choice only to games whose shader map holds their own upscaler (an NDSR pack's network: game.py upscaler_keys)."""
from pathlib import Path
import sys,tempfile,unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'games'))
import settings

class ResolutionSetting(unittest.TestCase):
    def test_verified_rewrite_required(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(settings.nacp,'languages',return_value=['en-US']):
            p=Path(tmp)/'main.fixups.tsv'
            for header,supported in [('# BUILD_ID\t3c10ec35c5ef4c3686b4053afb0e58e7\n',False),
                                     ('# DYNAMIC_RESOLUTION\t1\n',True),('',False)]:
                p.write_text(header)
                rows=settings.build('010056B015FE8000',tmp,'unused')['settings']
                dr=[s for s in rows if s['env']=='DM_DYNAMIC_RESOLUTION']
                self.assertEqual(bool(dr),supported)
                if dr:self.assertEqual((dr[0]['kind'],dr[0]['default']),('toggle','0'))
                fps=next(s for s in rows if s['env']=='DM_FPS_TARGET')
                self.assertEqual(fps['default'],'60')
                self.assertEqual(fps['options'],[['30','30 fps'],['60','60 fps']])

class FrameRateOption(unittest.TestCase):
    def test_variable_rate_requires_verified_clocks(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(settings.nacp, 'languages', return_value=['en-US']):
            table = Path(tmp) / 'main.fixups.tsv'
            for variable in (False, True):
                table.write_text('# FRAME_STEP_VARIABLE\t1\n' if variable else '')
                rows = {s['env']: s for s in settings.build('01007EF00011E000', tmp, 'unused')['settings']}
                self.assertEqual('DM_VARIABLE_STEP' in rows, variable)
                if variable:
                    self.assertEqual(rows['DM_VARIABLE_STEP']['default'], '0')
                self.assertEqual(rows['DM_FPS_TARGET']['options'], [['30', '30 fps'], ['60', '60 fps']])

    def test_120_for_a_game_checked_at_that_speed_on_either_platform(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(settings.nacp,'languages',return_value=['en-US']):
            (Path(tmp)/'main.fixups.tsv').write_text('')
            for gid,platform,has in [('04007EF01F8AE000','mac',True),('04007EF01F8AE000','ios',True),('0100A1C00359C000','mac',True),('0100A1C00359C000','ios',True),('010056B015FE8000','mac',False),('010056B015FE8000','ios',False)]:   # Fortune's Weave (fps_max 120, a limiter the host writes), TowerFall (fps_max 120, no limiter: its present interval alone), NieR:Automata (none)
                with patch.dict(settings.os.environ,{'SETTINGS_PLATFORM':platform}):
                    fps=next(s for s in settings.build(gid,tmp,'unused')['settings'] if s['env']=='DM_FPS_TARGET')
                self.assertEqual(fps['default'],'60',gid)
                self.assertEqual(fps['options'],[['30','30 fps'],['60','60 fps']]+([['120','120 fps']] if has else []),(gid,platform))

    def test_40_only_where_the_frame_step_takes_ticks_of_1_120_s(self):
        """40 fps needs a frame step stub in ticks of 1/120 s (FRAME_STEP_120 in main's fixups table: Ocarina of Time's ratio stub); both platforms offer it, the host and iOS launcher check the screen"""
        with tempfile.TemporaryDirectory() as tmp,patch.object(settings.nacp,'languages',return_value=['en-US']):
            p=Path(tmp)/'main.fixups.tsv'
            for header,platform,has in [('# FRAME_STEP_120\t1\n','ios',True),('# FRAME_STEP_120\t1\n','mac',True),('','ios',False),('# DYNAMIC_RESOLUTION\t1\n','mac',False)]:
                p.write_text(header)
                with patch.dict(settings.os.environ,{'SETTINGS_PLATFORM':platform}):
                    fps=next(s for s in settings.build('0400486024DEC000',tmp,'unused')['settings'] if s['env']=='DM_FPS_TARGET')
                self.assertEqual(fps['default'],'60',(header,platform))
                self.assertEqual(fps['options'],[['30','30 fps']]+([['40','40 fps']] if has else [])+[['60','60 fps']],(header,platform))

    def test_sword_and_shield_offer_30_and_60_fps(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(settings.nacp, 'languages', return_value=['en-US']):
            (Path(tmp) / 'main.fixups.tsv').write_text('# FPS_CUT_MODE\t0xc000\n')
            for gid in ('0100ABF008968000', '01008DB008C2C000'):
                for platform in ('ios', 'mac'):
                    with patch.dict(settings.os.environ, {'SETTINGS_PLATFORM': platform, 'GFXAPI': 'nvn'}):
                        rows = {s['env']: s for s in settings.build(gid, tmp, 'unused')['settings']}
                    self.assertEqual(rows['DM_FPS_TARGET']['default'], '60', (gid, platform))
                    self.assertEqual(rows['DM_FPS_TARGET']['options'], [['30', '30 fps'], ['60', '60 fps']], (gid, platform))
                    self.assertEqual(rows['DM_FRAMEGEN']['needs'], 'DM_FPS_TARGET=30', (gid, platform))

class NativeResolutionSetting(unittest.TestCase):
    def test_every_game_offers_it_on_by_default_for_a_game_checked_at_that_size(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(settings.nacp,'languages',return_value=['en-US']):
            (Path(tmp)/'main.fixups.tsv').write_text('')
            for gid,platform,default in [('0100C49025D3E000','mac','1'),('0100C49025D3E000','ios','1'),('010056B015FE8000','mac','0'),('010056B015FE8000','ios','0')]:   # FC 27 (native_res 1), NieR:Automata (none)
                with patch.dict(settings.os.environ,{'SETTINGS_PLATFORM':platform}):
                    nr=[s for s in settings.build(gid,tmp,'unused')['settings'] if s['env']=='DM_NATIVE_RESOLUTION']
                self.assertEqual(len(nr),1,(gid,platform))
                self.assertEqual((nr[0]['kind'],nr[0]['default']),('toggle',default),(gid,platform))

class UpscalerSetting(unittest.TestCase):
    def test_only_for_games_naming_their_upscaler(self):
        with tempfile.TemporaryDirectory() as tmp,patch.object(settings.nacp,'languages',return_value=['en-US']):
            root=Path(tmp)
            (root/'main.fixups.tsv').write_text('')
            profiles=root/'profiles'
            # Synthetic working profiles matching build_ipa_from_nsp.py's generated shader_map.tsv:
            # an NDSR compute shader (#NDSR@0x...) enables DM_UPSCALER; a profile without one does not.
            for gid,rows,shown in [
                ('040074A01BF12000','package\tindex\tstage\tdm_ctl_sha16\tsource\ncs.bin\t0\tcompute\t0123456789abcdef\t/Lib/agl/ndsr.bin#NDSR@0x0\n',True),
                ('040077201BE50000','package\tindex\tstage\tdm_ctl_sha16\tsource\ncs.bin\t0\tcompute\tfedcba9876543210\t/ndsr/upscale.bin#NDSR@0x100\n',True),
                ('010056B015FE8000','',False),
            ]:
                pdir=profiles/gid; pdir.mkdir(parents=True)
                (pdir/'game.tsv').write_text((Path(settings.__file__).resolve().parent/gid/'game.tsv').read_text(encoding='utf-8'),encoding='utf-8')
                if rows:(pdir/'shader_map.tsv').write_text(rows,encoding='utf-8')
                with patch.dict(settings.os.environ,{'DM_GAMES_DIR':str(profiles),'DM_GAMES_FIRST':'1'}):
                    up=[s for s in settings.build(gid,tmp,'unused')['settings'] if s['env']=='DM_UPSCALER']
                self.assertEqual(bool(up),shown,gid)
                if up:self.assertEqual((up[0]['default'],up[0]['options']),('game',[['game',"Game's own"],['metalfx','MetalFX']]))

if __name__=='__main__':unittest.main()
