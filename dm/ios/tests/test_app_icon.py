"""The app icon step of build_ipa.sh: a readable image becomes the asset catalog's 1024x1024 icon; an empty or non-image file stops the build naming the file.
Only that step runs (sips, no Xcode or game files)."""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib

REPO = Path(__file__).resolve().parents[3]
SCRIPT = (REPO / 'dm/ios/tools/build_ipa.sh').read_text()
ICON_STEP = SCRIPT[SCRIPT.index('# App icon: the game'):SCRIPT.index('# A prepared Xcode project is signed')]
PREAMBLE = 'set -u\nt() { echo "$*"; }; die() { echo "FAIL: $*" >&2; exit 1; }\n'
APP_ICON = 'Gen/Assets.xcassets/AppIcon.appiconset/icon.png'


def png(width, height, color=None):   # an opaque RGB picture, enough for sips to read
    def chunk(kind, data): return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    if color is None:
        rows = b''.join(b'\0' + b'\x80' * width * 3 for _ in range(height))
    else:
        rows = b''.join(b'\0' + b''.join(bytes(color(x, y)) for x in range(width)) for y in range(height))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')


def sample_rgb(path, points):   # read RGB pixels from an image via sips -> BMP (no third-party imaging package)
    bmp = path.with_suffix('.bmp')
    subprocess.run(['sips', '-s', 'format', 'bmp', str(path), '--out', str(bmp)], check=True, capture_output=True)
    data = bmp.read_bytes()
    off = struct.unpack_from('<I', data, 10)[0]
    w, h = struct.unpack_from('<ii', data, 18)
    bpp = struct.unpack_from('<H', data, 28)[0]
    ch = bpp // 8
    stride = ((w * ch + 3) // 4) * 4
    out = []
    for x, y in points:
        row = (h - 1 - y) if h > 0 else y
        i = off + row * stride + x * ch
        out.append((data[i + 2], data[i + 1], data[i]))
    return out


@unittest.skipUnless(shutil.which('sips'), 'needs macOS sips')
class AppIconTests(unittest.TestCase):
    def icon_step(self, name, data, points=(), platform=None, keep=None):
        """Runs the step with DM_ICON naming a file of these bytes (None: no such file); returns the result, whether the app icon is set, the icon's path, size output, and any sampled RGB pixels"""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'Gen').mkdir()
            icon = root / name
            if data is not None: icon.write_bytes(data)
            env = {k: v for k, v in os.environ.items() if not k.startswith('DM_')}
            env.update(DM_ICON=str(icon), ROMFS=str(root / 'romfs'))
            if platform: env['DM_PLATFORM'] = platform
            result = subprocess.run(['/bin/bash', '-c', PREAMBLE + ICON_STEP], cwd=root, env=env, capture_output=True, text=True)
            xcconfig = root / 'Gen/dm.xcconfig'
            set_icon = xcconfig.exists() and 'DM_APPICON = AppIcon' in xcconfig.read_text()
            out_png = root / APP_ICON
            size = subprocess.run(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', str(out_png)], capture_output=True, text=True).stdout if out_png.exists() else ''
            pixels = sample_rgb(out_png, points) if points and out_png.exists() else []
            if keep is not None: shutil.copytree(root / 'Gen', keep)
            return result, set_icon, str(icon), size, pixels

    def test_an_image_becomes_the_1024_icon(self):
        result, set_icon, _, size, _ = self.icon_step('icon.png', png(256, 256))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(set_icon)
        self.assertIn('pixelWidth: 1024', size); self.assertIn('pixelHeight: 1024', size)

    # visionOS: actool ignores a flat appiconset (warning "has an unassigned child", no Assets.car, no icon on the headset); it needs a layered
    # AppIcon.solidimagestack of Front, Middle and Back layers.
    def test_visionos_icon_is_a_layered_stack_that_actool_compiles(self):
        with tempfile.TemporaryDirectory() as temporary:
            keep = Path(temporary) / 'Gen'
            result, set_icon, _, _, _ = self.icon_step('icon.png', png(256, 256), platform='visionos', keep=keep)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(set_icon)
            catalog = keep / 'Assets.xcassets'
            self.assertFalse((catalog / 'AppIcon.appiconset').exists(), 'one AppIcon asset only')
            stack = catalog / 'AppIcon.solidimagestack'
            for layer in ('Front', 'Middle', 'Back'):
                image = stack / f'{layer}.solidimagestacklayer/Content.imageset/icon.png'
                self.assertTrue(image.is_file(), layer)
                size = subprocess.run(['sips', '-g', 'pixelWidth', '-g', 'pixelHeight', str(image)], capture_output=True, text=True).stdout
                self.assertIn('pixelWidth: 1024', size, layer); self.assertIn('pixelHeight: 1024', size, layer)
            if not shutil.which('xcrun'): return
            out = Path(temporary) / 'out'; out.mkdir()
            compiled = subprocess.run(['xcrun', 'actool', str(catalog), '--compile', str(out), '--output-format', 'human-readable-text', '--notices', '--warnings',
                                       '--app-icon', 'AppIcon', '--output-partial-info-plist', str(out / 'p.plist'), '--target-device', 'vision',
                                       '--minimum-deployment-target', '27.0', '--platform', 'xros'], capture_output=True, text=True)
            self.assertNotIn('warning', compiled.stdout + compiled.stderr)
            self.assertTrue((out / 'Assets.car').is_file(), compiled.stdout + compiled.stderr)
            info = subprocess.run(['xcrun', 'assetutil', '--info', str(out / 'Assets.car')], capture_output=True, text=True).stdout
            self.assertIn('SolidImageStack', info)

    def test_non_square_image_is_centre_cropped(self):
        # 80x120 and 120x80 also catch string-vs-numeric comparison ("80" > "120" lexicographically)
        cases = (
            ('portrait', 80, 120, lambda x, y: (0, 255, 0) if 20 <= y < 100 else (255, 0, 0)),
            ('landscape', 120, 80, lambda x, y: (0, 255, 0) if 20 <= x < 100 else (255, 0, 0)),
        )
        points = ((8, 8), (512, 512), (1015, 1015), (8, 1015), (1015, 8))
        for label, w, h, color in cases:
            with self.subTest(label=label):
                result, set_icon, _, size, pixels = self.icon_step('cover.png', png(w, h, color), points=points)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(set_icon)
                self.assertIn('pixelWidth: 1024', size); self.assertIn('pixelHeight: 1024', size)
                self.assertEqual(pixels, [(0, 255, 0)] * len(points))

    def test_no_icon_file_leaves_the_icon_blank(self):
        result, set_icon, _, _, _ = self.icon_step('icon.jpg', None)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(set_icon)

    def test_an_empty_or_non_image_file_stops_naming_it(self):
        for name, data in (('icon.jpg', b''), ('icon.jpg', b'not an image\n'), ('icon.png', b'not an image\n')):
            with self.subTest(name=name, data=data):
                result, set_icon, icon, _, _ = self.icon_step(name, data)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn(icon, result.stderr)
                self.assertIn('JPEG or PNG', result.stderr)
                self.assertFalse(set_icon)


if __name__ == '__main__':
    unittest.main()
