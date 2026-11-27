import unittest

from PIL import Image

from main import encode_image, WIDTH, HEIGHT, FRAME_BYTES


class FrameEncodingTests(unittest.TestCase):
    def test_white_frame_has_exact_length_and_white_bits(self):
        payload = encode_image(Image.new("1", (WIDTH, HEIGHT), 1))
        self.assertEqual(payload, b"\xff" * FRAME_BYTES)

    def test_pixel_order_polarity_and_row_stride(self):
        image = Image.new("1", (WIDTH, HEIGHT), 1)
        for pixel in ((0, 0), (7, 0), (8, 0), (647, 0), (0, 1), (647, 479)):
            image.putpixel(pixel, 0)
        payload = encode_image(image)
        self.assertEqual(len(payload), 38880)
        self.assertEqual(payload[0:2], b"\x7e\x7f")
        self.assertEqual(payload[80:82], b"\xfe\x7f")
        self.assertEqual(payload[-1], 0xfe)
        self.assertEqual(payload[82:-1], b"\xff" * (38880 - 83))

    def test_threshold_and_reject_wrong_dimensions(self):
        image = Image.new("L", (WIDTH, HEIGHT), 128)
        image.putpixel((0, 0), 127)
        self.assertEqual(encode_image(image)[0], 0x7f)
        with self.assertRaises(ValueError):
            encode_image(Image.new("1", (480, 648), 1))


if __name__ == "__main__":
    unittest.main()
