"""Offline, in-memory pixel assertions; no customer images or model calls."""
import unittest
from io import BytesIO
from struct import pack
from zlib import compress, crc32

from PIL import Image, ImageDraw, ImageOps

from src.product_images import replace_background
from src.scene_cleanup import SceneCleanupError, cleanup_scene


def encode(image, fmt="PNG", **options):
    result = BytesIO()
    image.save(result, format=fmt, **options)
    return result.getvalue()


def damage(original, mask):
    marked = original.copy()
    marked.paste((255, 0, 255), mask=mask)
    return encode(marked)


class SceneCleanupTests(unittest.TestCase):
    def setUp(self):
        self.size = (31, 19)
        self.plane = Image.new("RGB", self.size)
        for y in range(19):
            for x in range(31):
                self.plane.putpixel((x, y), (3*x + 2*y, 190 - 4*x - y, 2*x + 6*y))
        self.mask = Image.new("L", self.size)
        draw = ImageDraw.Draw(self.mask)
        draw.ellipse((5, 3, 18, 15), fill=255)
        draw.rectangle((9, 8, 12, 11), fill=0)  # Keep a hole in the repaired area.
        draw.line((22, 5, 22, 14), fill=255)    # Separate single-pixel-wide runs.

    def assert_rgb_png(self, encoded, expected):
        with Image.open(BytesIO(encoded)) as actual:
            self.assertEqual((actual.format, actual.mode, actual.size),
                             ("PNG", "RGB", expected.size))
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertFalse(actual.getexif())

    def test_horizontal_preserves_a_sharp_table_edge_and_unmasked_holes(self):
        # Sharp discontinuity across rows: interpolation must not blur it.
        self.plane.paste((39, 102, 29), (0, 10, 31, 19))
        self.plane.putpixel((10, 9), (255, 9, 0))  # Interior hole detail.
        got = cleanup_scene(damage(self.plane, self.mask), encode(self.mask.convert("1")))
        self.assert_rgb_png(got, self.plane)

    def test_vertical_repairs_a_region_touching_side_using_column_anchors(self):
        self.plane.paste((18, 33, 90), (0, 0, 8, 19))
        self.mask.paste(255, (0, 4, 3, 13))
        bad = damage(self.plane, self.mask)
        mask = encode(self.mask.convert("RGB"))
        with self.assertRaises(SceneCleanupError):
            cleanup_scene(bad, mask)
        self.assert_rgb_png(cleanup_scene(bad, mask, method="vertical"), self.plane)

    def test_clone_repeats_exact_texture_only_inside_irregular_selection(self):
        texture = Image.new("RGB", (61, 25))
        for y in range(25):
            for x in range(61):
                texture.putpixel((x, y), (x % 31, (x % 31 * y) % 256, y * 9))
        mask = Image.new("L", texture.size)
        mask.paste(self.mask, (31, 0))
        # Donor differs in a hole; a rectangular paste would corrupt this.
        texture.putpixel((41, 9), (192, 3, 219))
        result = cleanup_scene(damage(texture, mask), encode(mask),
                               method="clone", source=(5, 3))
        self.assert_rgb_png(result, texture)

    def test_half_up_interpolation_and_dimensions(self):
        line = Image.new("RGB", (3, 1))
        line.putdata([(0, 251, 50), (0, 0, 0), (255, 0, 19)])
        mask = Image.frombytes("L", line.size, bytes([0, 255, 0]))
        result = cleanup_scene(encode(line), encode(mask))
        line.putpixel((1, 0), (128, 126, 35))
        self.assert_rgb_png(result, line)

    def test_jpeg_outside_mask_keeps_original_decoded_pixels(self):
        # Encoding again as JPEG would change even pixels far from the edit.
        marked = self.plane.copy()
        marked.paste((251, 1, 3), mask=self.mask)
        raw = encode(marked, "JPEG", quality=79)
        with Image.open(BytesIO(raw)) as original:
            with Image.open(BytesIO(cleanup_scene(raw, encode(self.mask)))) as result:
                protected = ImageOps.invert(self.mask)
                difference = 0
                for y in range(self.size[1]):
                    for x in range(self.size[0]):
                        if original.getpixel((x, y)) != result.getpixel((x, y)):
                            difference += 1
                            self.assertFalse(protected.getpixel((x, y)))
                self.assertGreater(difference, 0)

    def test_fragmented_mask_rejected_instead_of_a_partial_result(self):
        size = (513, 257)
        stripes = Image.frombytes("L", size, (b"\x00\xff"*256 + b"\x00") * 257)
        with self.assertRaisesRegex(SceneCleanupError, "零碎"):
            cleanup_scene(encode(Image.new("RGB", size)), encode(stripes))

    def test_mask_must_have_both_binary_colors_and_match_oriented_scene(self):
        colored = self.mask.convert("RGB")
        colored.putpixel((10, 9), (255, 255, 254))
        alpha = self.mask.convert("RGBA")
        alpha.putpixel((2, 3), (0, 0, 0, 0))
        gray = self.mask.copy()
        gray.putpixel((21, 1), 128)
        animated = encode(self.mask, save_all=True, append_images=[gray])
        for i, mask in enumerate((
                None, b"", b"bad", encode(self.mask, "JPEG"),
                encode(Image.new("L", self.size, 0)), encode(Image.new("L", self.size, 255)),
                encode(self.mask.crop((0, 0, 30, 19))), encode(self.mask.rotate(90, expand=True)),
                encode(gray), encode(alpha), encode(colored), animated)):
            with self.subTest(index=i), self.assertRaises(SceneCleanupError):
                cleanup_scene(encode(self.plane), mask)

    def test_reject_16bit_near_white_before_pillow_downsampling(self):
        # Saving via Pillow would silently truncate precision. Construct one
        # scanline with a (65534,65534,65534) center pixel, not pure white.
        def chunk(tag, data):
            return pack(">I", len(data)) + tag + data + pack(">I", crc32(tag + data))

        header = pack(">IIBBBBB", 3, 1, 16, 2, 0, 0, 0)
        row = b"\x00" + pack(">9H", 0, 0, 0, 65534, 65534, 65534, 0, 0, 0)
        mask = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                + chunk(b"IDAT", compress(row)) + chunk(b"IEND", b""))
        with self.assertRaises(SceneCleanupError):
            cleanup_scene(encode(Image.new("RGB", (3, 1))), mask)

    def test_clean_sampling_margin_or_clone_avoids_color_bleed_near_detail(self):
        pristine = Image.new("RGB", (19, 2), (131, 147, 219))
        pristine.putpixel((8, 0), (0, 4, 7))
        mask = Image.new("L", pristine.size)
        mask.paste(255, (1, 0, 8, 1))
        # A painted detail touches the selection. Clone from the second row
        # instead of borrowing a color from that detail.
        marked = damage(pristine, mask)
        self.assert_rgb_png(cleanup_scene(marked, encode(mask),
                                          method="clone", source=(1, 1)), pristine)
        # When a clean margin is available, interpolation also works.
        mask.putpixel((7, 0), 0)
        self.assert_rgb_png(cleanup_scene(damage(pristine, mask), encode(mask)), pristine)

    def test_reject_invalid_scene_method_and_ambiguous_sampling(self):
        for scene in (None, b"", b"not an image", encode(Image.new("RGBA", self.size))):
            with self.assertRaises(SceneCleanupError):
                cleanup_scene(scene, encode(self.mask))
        for kwargs in ({"method": "auto"}, {"method": "vertical", "source": (0, 0)},
                       {"method": "clone"}):
            with self.subTest(options=kwargs), self.assertRaises(SceneCleanupError):
                cleanup_scene(encode(self.plane), encode(self.mask), **kwargs)
        for source in ((1,), (1, 0.0), (0, False), (-1, 0), (30, 1), (5, 3), (0, 0)):
            with self.subTest(source=source), self.assertRaises(SceneCleanupError):
                cleanup_scene(encode(self.plane), encode(self.mask),
                              method="clone", source=source)

    def test_oriented_scene_and_composite_keep_every_opaque_product_pixel(self):
        raw = Image.open(BytesIO(damage(self.plane, self.mask)))
        exif = Image.Exif()
        exif[274] = 6
        exif[270] = "synthetic metadata"
        stored = raw.transpose(Image.Transpose.ROTATE_90)
        scene = encode(stored, exif=exif)
        with Image.open(BytesIO(scene)) as check:
            self.assertEqual(ImageOps.exif_transpose(check).size, self.size)
        repaired = cleanup_scene(scene, encode(self.mask))
        self.assert_rgb_png(repaired, self.plane)
        product = Image.new("RGBA", self.size)
        product.paste((7, 4, 18, 255), (7, 5, 17, 12))
        product.putpixel((10, 6), (184, 94, 41, 255))
        actual = replace_background(encode(product), repaired)
        expected = self.plane.copy()
        expected.paste(product.convert("RGB"), mask=product.getchannel("A"))
        self.assert_rgb_png(actual, expected)

    def test_aligned_plate_preserves_pattern_and_original_unmasked_pixels(self):
        plate = self.plane.copy()
        plate.paste((230, 90, 34), (11, 6, 17, 13))  # distinct texture hidden in the damaged image
        original = Image.open(BytesIO(damage(plate, self.mask)))
        original.putpixel((30, 18), (255, 0, 255))  # intentional difference outside band
        expected = original.copy()
        expected.paste(plate, mask=self.mask)
        exif = Image.Exif()
        exif[274] = 6
        raw_plate = encode(plate.transpose(Image.Transpose.ROTATE_90), exif=exif)
        got = cleanup_scene(encode(original), encode(self.mask), method="plate", repair_plate=raw_plate)
        self.assert_rgb_png(got, expected)

    def test_plate_rejects_incompatible_geometry_opacity_shift_exposure_or_method(self):
        marked = damage(self.plane, self.mask)
        mask = encode(self.mask)
        opaque = self.plane.convert("RGBA")
        opaque.putpixel((0, 0), (0, 0, 0, 254))
        shifted = self.plane.transform(self.size, Image.Transform.AFFINE, (1, 0, 6, 0, 1, 0))
        exposed = self.plane.point(lambda v: min(255, v + 21))
        tiny_ring = Image.new("L", self.size, 255)
        tiny_ring.putpixel((0, 0), 0)
        for options, selected in [
            ({"method": "plate"}, mask),
            ({"method": "plate", "repair_plate": encode(self.plane)}, None),
            ({"method": "horizontal", "repair_plate": encode(self.plane)}, mask),
            ({"method": "plate", "repair_plate": encode(self.plane.crop((0, 0, 30, 19)))}, mask),
            ({"method": "plate", "repair_plate": encode(opaque)}, mask),
            ({"method": "plate", "repair_plate": encode(shifted)}, mask),
            ({"method": "plate", "repair_plate": encode(exposed)}, mask),
            ({"method": "plate", "repair_plate": encode(self.plane)}, encode(tiny_ring)),
        ]:
            with self.subTest(method=options["method"]), self.assertRaises(SceneCleanupError):
                cleanup_scene(marked, selected, **options)
