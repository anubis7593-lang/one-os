"""Known clean plates, generated locally; not a real-shoe benchmark."""
import unittest
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw

from src.product_images import replace_background
from src.scene_cleanup import SceneCleanupError, cleanup_scene


def _png(im, **kwargs):
    out = BytesIO()
    im.save(out, format="PNG", **kwargs)
    return out.getvalue()


def _table():
    scene = Image.new("RGB", (160, 120), (229, 206, 186))
    scene.paste((207, 167, 104), (0, 79, 160, 120))
    return scene


def _occupied(plate):
    scene = plate.copy()
    draw = ImageDraw.Draw(scene)
    # A narrow faint shadow, its darker core, and one contiguous specimen.
    draw.ellipse((24, 80, 138, 91), fill=(206, 166, 103))
    draw.ellipse((32, 77, 129, 88), fill=(169, 129, 73))
    draw.polygon([(33, 45), (47, 42), (74, 53), (81, 45),
                  (102, 61), (127, 67), (130, 81), (35, 83)], fill=(0, 126, 65))
    draw.line([(35, 80), (129, 78)], fill=(252, 248, 242), width=4)
    draw.polygon([(51, 54), (73, 58), (52, 64)], fill=(229, 206, 186))
    return scene


class AutoSceneTests(unittest.TestCase):
    def test_opt_in_removes_central_object_and_connected_shadow_across_step(self):
        clean = _table()
        old = _png(_occupied(clean))
        with Image.open(BytesIO(cleanup_scene(old, None, method="auto"))) as repaired:
            self.assertEqual((repaired.mode, repaired.size), (clean.mode, clean.size))
            self.assertEqual(repaired.tobytes(), clean.tobytes())

    def test_smooth_gradient_and_exif_orientation(self):
        plate = _table()
        for x in range(plate.width):
            for y in range(plate.height):
                plate.putpixel((x, y), (40+round(57*x/159), 140-y//2, 76+round(33*x/159)))
        exif = Image.Exif()
        exif[274] = 6
        raw = _png(_occupied(plate).transpose(Image.Transpose.ROTATE_90), exif=exif)
        with Image.open(BytesIO(cleanup_scene(raw, None, method="auto"))) as repaired:
            self.assertEqual(repaired.size, plate.size)
            self.assertFalse(repaired.getexif())
            self.assertLessEqual(max(m for _, m in ImageChops.difference(plate, repaired).getextrema()), 1)
            for box in [(0, 0, 160, 42), (0, 92, 160, 120), (0, 0, 24, 120), (139, 0, 160, 120)]:
                self.assertEqual(repaired.crop(box).tobytes(), plate.crop(box).tobytes())

    def test_jpeg_simple_plate_limits_residual_and_preserves_clear_margins(self):
        plate = _table()
        raw = BytesIO()
        _occupied(plate).save(raw, format="JPEG", quality=90)
        data = raw.getvalue()
        with Image.open(BytesIO(data)) as decoded, Image.open(
                BytesIO(cleanup_scene(data, None, method="auto"))) as repaired:
            for y in range(plate.height):
                left = decoded.getpixel((0, y))
                right = decoded.getpixel((plate.width - 1, y))
                for x in range(plate.width):
                    rgb = repaired.getpixel((x, y))
                    if x < 15 or x >= 150 or y < 12 or y >= 109:
                        self.assertEqual(rgb, decoded.getpixel((x, y)))
                    for c in range(3):
                        estimated = left[c] + (right[c] - left[c]) * x / (plate.width - 1)
                        self.assertLessEqual(abs(rgb[c] - estimated), 3.6)

    def test_smaller_replacement_does_not_leave_old_outline_or_change_mark(self):
        clean = _table()
        old = _png(_occupied(clean))
        product = Image.new("RGBA", clean.size)
        draw = ImageDraw.Draw(product)
        draw.polygon([(53, 57), (104, 67), (101, 82), (55, 82)], fill=(10, 13, 26, 255))
        draw.line((56, 66, 68, 74), fill=(231, 170, 46, 255), width=2)
        product.putpixel((64, 73), (255, 255, 255, 255))
        # The default compositor must still respect an *uncleaned* scene.
        with Image.open(BytesIO(replace_background(_png(product), old))) as default:
            self.assertEqual(default.getpixel((45, 62)), (0, 126, 65))
        cleaned = cleanup_scene(old, None, method="auto")
        with Image.open(BytesIO(replace_background(_png(product), cleaned))) as result:
            clean.paste(product.convert("RGB"), mask=product.getchannel("A"))
            self.assertEqual(result.tobytes(), clean.tobytes())

    def test_uncertain_candidates_require_a_mask_not_a_guessed_result(self):
        occupied = _occupied(_table())
        noisy = occupied.copy()
        draw = ImageDraw.Draw(noisy)
        for x in range(5, noisy.width, 8):
            draw.line((x, 0, x, noisy.height-1), fill=(51, 73, 129))
        # Off-center graphics must not be erased because something is centered.
        sign = occupied.copy()
        ImageDraw.Draw(sign).rectangle((25, 18, 57, 28), fill="black")
        clipped = occupied.copy()
        ImageDraw.Draw(clipped).rectangle((0, 50, 38, 71), fill=(0, 126, 65))
        pair = _table()
        draw = ImageDraw.Draw(pair)
        draw.rectangle((30, 42, 60, 81), fill="black")
        draw.rectangle((94, 42, 129, 81), fill="green")
        off_center = _table()
        ImageDraw.Draw(off_center).rectangle((14, 30, 55, 70), fill="black")
        low_contrast = _table()
        ImageDraw.Draw(low_contrast).rectangle((41, 35, 120, 72), fill=(228, 205, 185))
        for name, candidate in (("blank", _table()), ("texture", noisy), ("extra sign", sign),
                                ("clipped", clipped), ("two objects", pair),
                                ("off center", off_center), ("faint", low_contrast)):
            with self.subTest(name=name), self.assertRaisesRegex(SceneCleanupError, "蒙版"):
                cleanup_scene(_png(candidate), None, method="auto")

    def test_jpeg_does_not_silently_remove_a_separate_prop(self):
        scene = _occupied(_table()).resize((800, 600), Image.Resampling.NEAREST)
        ImageDraw.Draw(scene).rectangle((180, 70, 370, 130), fill=(30, 23, 5))
        raw = BytesIO()
        scene.save(raw, format="JPEG", quality=90)
        with self.assertRaisesRegex(SceneCleanupError, "蒙版"):
            cleanup_scene(raw.getvalue(), None, method="auto")

    def test_refuses_ambiguous_sample_edges_tiny_images_and_overlarge_objects(self):
        opposite_edges = _occupied(_table())
        opposite_edges.paste((20, 23, 29), (0, 0, 24, 120))
        too_large = _table()
        too_large.paste((0, 0, 0), (14, 12, 146, 105))
        tiny = _occupied(_table()).resize((48, 36), Image.Resampling.NEAREST)
        for candidate in (opposite_edges, too_large, tiny):
            with self.subTest(size=candidate.size), self.assertRaisesRegex(SceneCleanupError, "蒙版"):
                cleanup_scene(_png(candidate), None, method="auto")

    def test_rejects_conflicting_inputs_and_transparent_scenes(self):
        old = _png(_occupied(_table()))
        mask = Image.new("L", (160, 120))
        mask.paste(255, (22, 40, 144, 92))
        for raw, supplied, source in ((old, _png(mask), None), (old, None, (1, 2)),
                                       (_png(Image.new("RGBA", (160, 120))), None, None)):
            with self.subTest(source=source), self.assertRaises(SceneCleanupError):
                cleanup_scene(raw, supplied, method="auto", source=source)
