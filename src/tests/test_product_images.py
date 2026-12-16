"""Offline, synthetic-only checks for the product image executor."""
import random
from io import BytesIO

import pytest
from PIL import Image, ImageDraw, ImageOps

from src import product_images as pi


def encode(im, fmt="PNG", **options):
    buf = BytesIO()
    im.save(buf, format=fmt, **options)
    return buf.getvalue()


def scene():
    return encode(Image.new("RGB", (24, 12), (25, 115, 204)))


def shoe():
    im = Image.new("RGBA", (20, 16))
    draw = ImageDraw.Draw(im)
    draw.rectangle((3, 4, 16, 11), fill=(22, 33, 48, 255))
    draw.line((3, 11, 16, 11), fill=(9, 14, 18, 255))
    draw.point((7, 6), fill=(255, 255, 255, 255))
    draw.point((9, 7), fill=(220, 26, 32, 255))
    draw.point((10, 12), fill=(15, 27, 36, 128))
    return im


def test_transparent_opaque_pixels_unchanged_and_shadow_blended():
    original = shoe()
    data = pi.replace_background(encode(original), scene())
    with Image.open(BytesIO(data)) as result:
        assert (result.format, result.mode, result.size) == ("PNG", "RGB", original.size)
        for y in range(original.height):
            for x in range(original.width):
                r, g, b, a = original.getpixel((x, y))
                expected = tuple((fg*a + bg*(255-a) + 127)//255
                                 for fg, bg in zip((r, g, b), (25, 115, 204)))
                assert result.getpixel((x, y)) == expected


def test_only_connected_exact_background_removed():
    original = shoe()
    white = Image.new("RGB", original.size, "white")
    white.paste(original, mask=original.getchannel("A"))
    white.putpixel((2, 5), (255, 255, 254))
    with Image.open(BytesIO(pi.replace_background(encode(white), scene()))) as result:
        assert result.getpixel((0, 0)) == (25, 115, 204)
        assert result.getpixel((7, 6)) == (255, 255, 255)
        assert result.getpixel((2, 5)) == (255, 255, 254)
        assert result.getpixel((9, 7)) == (220, 26, 32)


def test_scanline_fill_matches_reference_four_connected_fill():
    rng = random.Random(2019)
    for _ in range(20):
        w, h = rng.randint(12, 28), rng.randint(12, 28)
        mask = Image.frombytes("L", (w, h), bytes(
            255 if rng.randrange(3) == 0 else 0 for _ in range(w * h)
        ))
        ImageDraw.Draw(mask).rectangle((0, 0, w-1, h-1), outline=0)
        expected = mask.copy()
        ImageDraw.floodfill(expected, (0, 0), 1)
        expected = expected.point(lambda x: 0 if x == 1 else 255)
        assert pi._border_matte(mask).tobytes() == expected.tobytes()


def test_exact_color_only_diagonally_connected_is_not_removed():
    im = Image.new("RGB", (11, 9), "white")
    ImageDraw.Draw(im).rectangle((2, 1, 8, 7), fill="black")
    im.putpixel((2, 1), (255, 255, 255))
    im.putpixel((3, 2), (255, 255, 255))
    with Image.open(BytesIO(pi.replace_background(encode(im), scene()))) as result:
        assert result.getpixel((2, 1)) == (25, 115, 204)
        assert result.getpixel((3, 2)) == (255, 255, 255)


def test_background_fitted_not_product():
    background = Image.new("RGB", (100, 20), "red")
    ImageDraw.Draw(background).rectangle((15, 0, 84, 19), fill="green")
    original = shoe()
    with Image.open(BytesIO(pi.replace_background(encode(original), encode(background)))) as result:
        assert result.size == original.size
        assert result.getpixel((0, 0)) == (0, 128, 0)
        assert result.getpixel((9, 7)) == (220, 26, 32)


def test_orientation_and_metadata():
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "synthetic metadata"
    source = encode(shoe(), exif=exif)
    with Image.open(BytesIO(source)) as im:
        oriented = ImageOps.exif_transpose(im)
    with Image.open(BytesIO(pi.replace_background(source, scene()))) as result:
        assert result.size == (16, 20)
        assert result.getpixel((8, 9)) == oriented.getpixel((8, 9))[:3]
        assert not result.getexif()


@pytest.mark.parametrize("raw", [None, b"", b"not an image", b"x"*(pi.MAX_BYTES+1)])
def test_reject_invalid_input_on_either_side(raw):
    for src, bg in ((raw, scene()), (encode(shoe()), raw)):
        with pytest.raises(pi.ProductImageError):
            pi.replace_background(src, bg)


def test_bad_masks_and_nonuniform_border_rejected():
    bad = Image.new("RGB", (20, 16), "white")
    ImageDraw.Draw(bad).rectangle((0, 4, 10, 11), fill="black")
    for im in (bad, Image.new("RGB", (20, 16), "white"),
               Image.new("RGBA", (20, 16)), Image.new("RGBA", (20, 16), (0, 0, 0, 128))):
        with pytest.raises(pi.ProductImageError):
            pi.replace_background(encode(im), scene())
    with pytest.raises(pi.ProductImageError, match="不透明背景"):
        pi.replace_background(encode(shoe()), encode(shoe()))


def test_frame_and_resource_limits(monkeypatch):
    apng = encode(shoe(), save_all=True, append_images=[Image.new("RGBA", (20, 16))])
    with pytest.raises(pi.ProductImageError, match="多帧"):
        pi.replace_background(apng, scene())
    long = encode(Image.new("L", (pi.MAX_EDGE+1, 1)))
    with pytest.raises(pi.ProductImageError, match="超过"):
        pi.replace_background(long, scene())
    monkeypatch.setattr(pi, "MAX_PIXELS", 300)
    with pytest.raises(pi.ProductImageError, match="超过"):
        pi.replace_background(encode(shoe()), scene())


def test_single_frame_jpeg_scene_and_truncated_data():
    jpg = encode(Image.new("RGB", (20, 16), "purple"), "JPEG")
    with Image.open(BytesIO(pi.replace_background(encode(shoe()), jpg))) as result:
        assert result.getpixel((9, 7)) == (220, 26, 32)
    with pytest.raises(pi.ProductImageError):
        pi.replace_background(encode(shoe()), jpg[:len(jpg)//2])


def test_reviewed_product_matte_on_busy_jpeg_preserves_every_decoded_pixel(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # Contrasting textured backdrop, a near-white highlight and a colored detail.
    source = Image.new("RGB", (32, 24))
    source.putdata([(x * 7, y * 10, (x * 17 + y * 9) % 256)
                    for y in range(source.height) for x in range(source.width)])
    draw = ImageDraw.Draw(source)
    draw.rectangle((5, 5, 26, 19), fill=(19, 21, 29))
    draw.line((9, 10, 16, 13), fill=(247, 22, 13), width=3)
    draw.point((7, 8), fill=(253, 253, 254))
    photo = encode(source, "JPEG", quality=93)
    mask = Image.new("L", source.size)
    mask.paste(255, (5, 5, 27, 20))
    mask.putpixel((12, 14), 0)
    mask.putpixel((5, 6), 128)
    with pytest.raises(pi.ProductImageError, match="纯色边框"):
        pi.replace_background(photo, scene())
    with Image.open(BytesIO(photo)) as decoded:
        expected = Image.new("RGB", source.size, (25, 115, 204))
        expected.paste(decoded, mask=mask)
        result = pi.replace_background(photo, scene(), product_mask=encode(mask))
        with Image.open(BytesIO(result)) as actual:
            assert actual.mode == "RGB" and actual.size == source.size
            assert actual.tobytes() == expected.tobytes()
            assert actual.getpixel((9, 10)) == decoded.getpixel((9, 10))
            assert actual.getpixel((12, 14)) == (25, 115, 204)
    assert not list(tmp_path.iterdir())  # the compositor writes no assets or temporary files


def test_reviewed_mask_preserves_native_alpha_without_double_fading():
    subject = Image.new("RGBA", (7, 1), (255, 255, 255, 255))
    subject.putalpha(Image.frombytes("L", subject.size, bytes([0, 255, 128, 128, 128, 255, 255])))
    mask = Image.frombytes("L", subject.size, bytes([255, 0, 127, 128, 191, 7, 255]))
    black = encode(Image.new("RGB", (7, 1)))
    result = pi.replace_background(encode(subject), black, product_mask=encode(mask))
    with Image.open(BytesIO(result)) as output:
        assert output.getchannel("R").tobytes() == bytes([0, 0, 127, 128, 128, 7, 255])
    only_hidden = Image.frombytes("L", subject.size, bytes([255, 0, 0, 0, 0, 0, 0]))
    with pytest.raises(pi.ProductImageError, match="不透明"):
        pi.replace_background(encode(subject), black, product_mask=encode(only_hidden))


def test_reviewed_mask_matches_visible_exif_orientation_not_raw_dimensions():
    source = Image.new("RGB", (8, 6), (17, 18, 20))
    source.putpixel((1, 4), (244, 133, 37))
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "not copied"
    photo = encode(source, exif=exif)
    mask = Image.new("L", source.size)
    mask.putpixel((1, 4), 255)
    with pytest.raises(pi.ProductImageError, match="尺寸"):
        pi.replace_background(photo, scene(), product_mask=encode(mask))
    for oriented in (encode(mask, exif=exif), encode(mask.transpose(Image.Transpose.ROTATE_270))):
        with Image.open(BytesIO(pi.replace_background(photo, scene(), product_mask=oriented))) as result:
            assert result.size == (6, 8)
            assert result.getpixel((1, 1)) == (244, 133, 37)
            assert result.getpixel((1, 4)) == (25, 115, 204)
            assert not result.getexif()


def test_reviewed_mask_allows_only_single_frame_lossless_greyscale_values():
    subject = encode(shoe())
    mask = Image.new("L", (20, 16))
    mask.paste(255, (3, 4, 17, 12))
    expected = pi.replace_background(subject, scene(), product_mask=encode(mask))
    for mode in ("1", "LA", "RGB", "RGBA", "P"):
        assert pi.replace_background(subject, scene(), product_mask=encode(mask.convert(mode))) == expected
    tinted = mask.convert("RGB")
    tinted.putpixel((13, 8), (254, 255, 255))
    mixed = mask.convert("LA")
    mixed.putpixel((13, 8), (255, 254))
    damaged = bytearray(encode(mask))
    damaged[-13] ^= 1  # Invalid CRC on the last data chunk.
    inputs = [
        b"", b"not a PNG", bytes(damaged), encode(mask)[:-1], encode(mask, "JPEG"), encode(mask, "WEBP", lossless=True),
        encode(mask)[:-8], encode(mask, transparency=0),
        encode(tinted), encode(mixed), encode(mask.convert("I;16")),
        encode(mask, save_all=True, append_images=[ImageOps.invert(mask)]),
        encode(mask.crop((0, 0, 20, 15))), encode(mask.transpose(Image.Transpose.TRANSPOSE)),
        *(encode(Image.new("L", mask.size, value)) for value in (0, 132, 255)),
    ]
    for invalid in inputs:
        with pytest.raises(pi.ProductImageError, match="商品蒙版"):
            pi.replace_background(subject, scene(), product_mask=invalid)


def test_reviewed_mask_checks_size_before_decode_and_keeps_default_path(monkeypatch):
    product, background = encode(shoe()), scene()
    before = pi.replace_background(product, background)
    assert before == pi.replace_background(product, background, product_mask=None)
    limit = max(len(product), len(background))
    monkeypatch.setattr(pi, "MAX_BYTES", limit)
    with pytest.raises(pi.ProductImageError, match="商品蒙版"):
        pi.replace_background(product, background, product_mask=b"X" * (limit + 1))
    with pytest.raises(pi.ProductImageError, match="商品蒙版"):
        pi.replace_background(product, background, product_mask=encode(Image.new("1", (4097, 1))))


def test_typical_phone_jpeg_rejected_and_small_proportional_copy_accepted():
    large = encode(Image.new("RGB", (4032, 3024), (25, 115, 204)), "JPEG")
    assert len(large) < pi.MAX_BYTES
    with pytest.raises(pi.ProductImageError, match="4032×3024.*600 万.*4096"):
        pi._decode(large)
    fitting = encode(Image.new("RGB", (2800, 2100), (25, 115, 204)), "JPEG")
    with pi._decode(fitting) as image:
        assert image.size == (2800, 2100)
