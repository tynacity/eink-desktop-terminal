from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image, ImageDraw

from image_processing import image_frame, load_image


class ImageProcessingTests(unittest.TestCase):
    def decoded(self, source, **options):
        payload = image_frame(source, **options)
        self.assertEqual(len(payload), 38880)
        return Image.frombytes("1", (648, 480), payload)

    def test_crop_keeps_center_and_removes_wide_edges(self):
        image = Image.new("RGB", (1296, 480), "white")
        ImageDraw.Draw(image).rectangle((324, 0, 971, 479), fill="black")
        result = self.decoded(image, conversion="threshold")
        self.assertEqual(result.getextrema(), (0, 0))

    def test_contain_preserves_whole_image_with_white_padding(self):
        for size, white_pixel in (((1296, 480), (324, 0)), ((480, 1296), (0, 240))):
            with self.subTest(size=size):
                result = self.decoded(Image.new("RGB", size, "black"), fit="contain")
                self.assertEqual(result.getpixel(white_pixel), 255)
                self.assertEqual(result.getpixel((324, 240)), 0)

    def test_threshold_and_photo_dithering_have_distinct_results(self):
        image = Image.new("L", (648, 480), 128)
        light = self.decoded(image, conversion="threshold", threshold=128)
        dark = self.decoded(image, conversion="threshold", threshold=129)
        photo = self.decoded(image)
        self.assertEqual(light.getextrema(), (255, 255))
        self.assertEqual(dark.getextrema(), (0, 0))
        black_count = photo.histogram()[0]
        self.assertTrue(150000 < black_count < 160000)

    def test_import_honors_exif_and_composites_transparency_over_white(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "orientation.png"
            source = Image.new("RGBA", (20, 10), (0, 0, 0, 0))
            exif = source.getexif()
            exif[274] = 6
            source.save(path, exif=exif)
            image = load_image(path)
            self.assertEqual(image.size, (10, 20))
            self.assertEqual(image.getpixel((0, 0)), (255, 255, 255))
            self.assertEqual(self.decoded(image).getextrema(), (255, 255))

    def test_small_image_is_scaled_and_bad_file_is_rejected(self):
        result = self.decoded(Image.new("RGB", (2, 2), "black"))
        self.assertEqual(result.getextrema(), (0, 0))
        with TemporaryDirectory() as folder:
            path = Path(folder) / "broken.png"
            path.write_bytes(b"not an image")
            with self.assertRaises(OSError):
                load_image(path)

    def test_photo_brightness_and_midtones_change_black_coverage(self):
        source = Image.new("L", (648, 480), 100)
        normal = self.decoded(source).histogram()[0]
        brighter = self.decoded(source, brightness=150).histogram()[0]
        lighter_midtones = self.decoded(source, gamma=180).histogram()[0]
        self.assertLess(brighter, normal)
        self.assertLess(lighter_midtones, normal)
        self.assertEqual(source.getextrema(), (100, 100))

    def test_crop_position_rotation_and_inversion(self):
        source = Image.new("RGB", (1296, 480), "white")
        ImageDraw.Draw(source).rectangle((0, 0, 647, 479), fill="black")
        self.assertEqual(self.decoded(source, crop_x=0).getextrema(), (0, 0))
        self.assertEqual(self.decoded(source, crop_x=100).getextrema(), (255, 255))
        self.assertEqual(self.decoded(source, crop_x=0, invert=True).getextrema(), (255, 255))
        turned = self.decoded(source, fit="contain", rotation=90)
        self.assertEqual(turned.getpixel((324, 130)), 0)
        self.assertEqual(turned.getpixel((324, 350)), 255)

    def test_tone_adjustments_keep_letterbox_white(self):
        result = self.decoded(Image.new("RGB", (1200, 300), "white"), fit="contain", brightness=50, invert=True)
        self.assertEqual(result.getpixel((324, 0)), 255)
        self.assertEqual(result.getpixel((0, 479)), 255)


if __name__ == "__main__":
    unittest.main()
