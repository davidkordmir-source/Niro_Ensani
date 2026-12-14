from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from niro.photos import is_photo, photo_extensions, portrait_bytes


class PhotoFormatsTests(unittest.TestCase):
    def test_known_formats_and_wrong_extension(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            photo_extensions()
            for encoding, name in (("JPEG", "PORTRAIT.JPG"), ("GIF", "motion.gif"), ("BMP", "old.bmp"),
                                   ("TIFF", "scan.tiff"), ("WEBP", "small.webp"), ("HEIF", "phone.HEIC"),
                                   ("PNG", "unlabeled"), ("ICO", "small.ico")):
                with self.subTest(encoding=encoding):
                    image = path / name
                    Image.new("RGB", (160, 200), "#247568").save(image, encoding)
                    self.assertTrue(is_photo(image))
                    converted = portrait_bytes(image)
                    self.assertIsNotNone(converted)
                    with Image.open(BytesIO(converted)) as portrait:
                        self.assertEqual(portrait.format, "PNG")
                        self.assertLessEqual(portrait.width, 320)
            self.assertIsNone(portrait_bytes(path / "missing.jpg"))

    def test_exif_orientation_is_applied_and_metadata_stripped(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rotated.JPEG"
            photo = Image.new("RGB", (640, 320), "#247568")
            exif = photo.getexif()
            exif[274] = 6
            photo.save(path, exif=exif)
            with Image.open(BytesIO(portrait_bytes(path))) as desk:
                self.assertEqual(desk.size, (210, 420))
                self.assertEqual(len(desk.getexif()), 0)
