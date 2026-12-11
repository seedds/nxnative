import io
import sys
import unittest
import tempfile
from pathlib import Path

try:
    from PIL import Image  # pyright: ignore[reportMissingImports]
except ImportError:
    Image = None

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import pack_nup  # pyright: ignore[reportMissingImports]


class FakePackage:
    def __init__(self, icon):
        self.icon = icon
        self.name = "Test NUP Package"

    def meta(self, **kwargs):
        return {pack_nup.T_ICON: self.icon}


def make_image(fmt, size=(264, 352), mode="RGB"):
    if Image is None:
        raise RuntimeError("Pillow is required for image generation")

    image = Image.new(mode, size, (255, 0, 0))
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return buffer.getvalue()


class TestNupWebP(unittest.TestCase):

    def setUp(self):
        if Image is None and self._testMethodName not in (
            "test_image_detection",
            "test_invalid_data_unchanged",
            "test_webp_without_pillow",
        ):
            self.skipTest("Pillow is not installed")
            
    def extract(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)

            pack_nup.control(FakePackage(data), output)

            return (output / "icon.jpg").read_bytes()

    def test_jpeg_unchanged(self):
        original = make_image("JPEG")
        result = self.extract(original)

        self.assertEqual(result, original)

    def test_png_unchanged(self):
        original = make_image("PNG")
        result = self.extract(original)

        self.assertEqual(result, original)

    def test_webp_conversion(self):
        if Image is None:
            self.skipTest("Pillow is not installed")

        original = make_image("WEBP")
        result = self.extract(original)

        with Image.open(io.BytesIO(result)) as image:
            image.load()

            self.assertEqual(image.format, "JPEG")
            self.assertEqual(image.size, (264, 352))
            self.assertEqual(image.mode, "RGB")

    def test_webp_transparency(self):
        if Image is None:
            self.skipTest("Pillow is not installed")

        image = Image.new("RGBA", (264, 352), (0, 0, 0, 0))

        buffer = io.BytesIO()
        image.save(buffer, format="WEBP", lossless=True)

        result = self.extract(buffer.getvalue())

        with Image.open(io.BytesIO(result)) as converted:
            converted.load()

            self.assertEqual(converted.format, "JPEG")
            self.assertEqual(converted.size, (264, 352))
            self.assertEqual(converted.getpixel((100, 100)), (0, 0, 0))

    def test_invalid_data_unchanged(self):
        original = b"INVALID_IMAGE_DATA"
        result = self.extract(original)

        self.assertEqual(result, original)

    def test_webp_without_pillow(self):
        import builtins
        from unittest.mock import patch

        original = b"RIFF" + bytes(4) + b"WEBP" + b"VP8X"
        real_import = builtins.__import__

        def blocked_import(name, *args, **kwargs):
            if name == "PIL" or name.startswith("PIL."):
                raise ImportError("Simulated missing Pillow")
            return real_import(name, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            messages = []

            with patch("builtins.__import__", side_effect=blocked_import):
                pack_nup.control(
                    FakePackage(original),
                    output,
                    say=messages.append
                )

            self.assertFalse((output / "icon.jpg").exists())
            self.assertTrue(any("Pillow is not installed" in m for m in messages))
    def test_image_detection(self):
        self.assertTrue(pack_nup.image(b"\xff\xd8\xff"))
        self.assertTrue(pack_nup.image(b"\x89PNG"))
        self.assertTrue(
            pack_nup.image(b"RIFF" + bytes(4) + b"WEBP")
        )
        self.assertFalse(pack_nup.image(b"INVALID"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
