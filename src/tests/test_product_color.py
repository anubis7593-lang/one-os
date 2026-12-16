"""Synthetic color-management checks. No downloaded ICC or product files."""
from io import BytesIO
from struct import pack
import zlib

import pytest
from PIL import Image, ImageCms

from src import product_images as pi
from src.scene_cleanup import cleanup_scene, SceneCleanupError


def encode(image, fmt="PNG", **opts):
    buf = BytesIO()
    image.save(buf, fmt, **opts)
    return buf.getvalue()


def profiles():
    # Synthetic RGB space: swap the red and blue primaries on a local sRGB
    # matrix. This gives an exact transform oracle without external profiles.
    srgb = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    other = bytearray(srgb)
    for i in range(132, 132+12*int.from_bytes(srgb[128:132], "big"), 12):
        tag = srgb[i:i+4]
        if tag in (b"rXYZ", b"bXYZ"):
            other[i:i+4] = b"bXYZ" if tag == b"rXYZ" else b"rXYZ"
    return srgb, bytes(other)


def subject():
    image = Image.new("RGBA", (12, 10))
    image.paste((184, 84, 47, 255), (2, 2, 9, 8))
    image.putpixel((5, 4), (63, 168, 237, 255))
    image.putpixel((5, 8), (28, 54, 102, 128))
    return image


def backdrop():
    return Image.new("RGB", (12, 10), (130, 98, 192))


@pytest.mark.parametrize("source,scene,swap", [
    (1, 0, True), (0, 1, True), (1, None, True), (None, 1, True),
    (1, 1, False), (0, 0, False), (None, None, False),
])
def test_only_background_converted_to_subject_space(source, scene, swap):
    tags = dict(enumerate(profiles()))
    image = subject()
    raw = pi.replace_background(encode(image, icc_profile=tags.get(source)),
                                encode(backdrop(), icc_profile=tags.get(scene)))
    with Image.open(BytesIO(raw)) as result:
        assert result.info.get("icc_profile") == tags.get(source)
        expected = Image.new("RGB", image.size, (192, 98, 130) if swap else (130, 98, 192))
        expected.paste(image.convert("RGB"), mask=image.getchannel("A"))
        assert result.tobytes() == expected.tobytes()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_reviewed_mask_retains_only_product_icc_after_exif_rotation(fmt):
    srgb, other = profiles()
    exif = Image.Exif()
    exif[274] = 6
    exif[270] = "synthetic description"
    photo = encode(subject().convert("RGB"), fmt, icc_profile=other, exif=exif)
    mask = Image.new("L", (10, 12))
    mask.paste(255, (1, 2, 9, 8))
    # A coverage map has numeric values, not a photographic color space.
    raw = pi.replace_background(photo, encode(backdrop(), icc_profile=srgb),
                                product_mask=encode(mask, icc_profile=srgb))
    with Image.open(BytesIO(raw)) as result:
        assert not result.getexif()
        assert result.info.get("icc_profile") == other
        assert result.size == (10, 12)
        expected = Image.new("RGB", result.size, (192, 98, 130))
        expected.paste(pi._decode(photo).convert("RGB"), mask=mask)
        assert result.tobytes() == expected.tobytes()


@pytest.mark.parametrize("method", ["horizontal", "vertical", "auto"])
def test_scene_cleaning_keeps_its_profile_until_final_composition(method):
    _, other = profiles()
    frame = Image.new("RGB", (96, 80), (130, 98, 192))
    frame.paste((25, 20, 31), (25, 25, 70, 57))
    mask = Image.new("L", frame.size)
    mask.paste(255, (25, 25, 70, 57))
    repaired = cleanup_scene(encode(frame, icc_profile=other),
                             None if method == "auto" else encode(mask), method=method)
    with Image.open(BytesIO(repaired)) as clean:
        assert clean.info.get("icc_profile") == other
        assert clean.getpixel((0, 0)) == (130, 98, 192)
    with Image.open(BytesIO(pi.replace_background(encode(subject()), repaired))) as output:
        assert output.getpixel((0, 0)) == (192, 98, 130)
        assert output.getpixel((5, 4)) == (63, 168, 237)
        assert not output.info.get("icc_profile")


def test_malformed_nonrgb_or_large_profiles_do_not_fall_back_silently():
    srgb, _ = profiles()
    lab = ImageCms.ImageCmsProfile(ImageCms.createProfile("LAB")).tobytes()
    for bad in (b"synthetic", lab, srgb[:-8], srgb+b"\0"*262144, bytes(512)):
        with pytest.raises(pi.ProductImageError, match="ICC"):
            pi.replace_background(encode(subject(), icc_profile=bad), encode(backdrop()))
        with pytest.raises(pi.ProductImageError, match="ICC"):
            pi.replace_background(encode(subject()), encode(backdrop(), icc_profile=bad))
        with pytest.raises(SceneCleanupError, match="ICC"):
            cleanup_scene(encode(backdrop(), icc_profile=bad), None, method="auto")


def sixteen_bit_png():
    # Pillow identifies this as RGB but would truncate 0x20aa and 0x20bb to 32.
    def chunk(tag, data):
        return pack(">I", len(data)) + tag + data + pack(">I", zlib.crc32(tag+data))

    raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", 2, 1, 16, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"\0"+pack(">6H", 0x20aa, 4, 5, 0x20bb, 4, 5)))
           + chunk(b"IEND", b""))
    return raw


def test_sixteen_bit_png_must_not_silently_lose_low_rgb_bytes():
    raw = sixteen_bit_png()
    with pytest.raises(pi.ProductImageError, match="8 位"):
        pi.replace_background(raw, encode(backdrop()),
                              product_mask=encode(Image.frombytes("L", (2, 1), b"\0\xff")))


def test_without_littlecms_only_untagged_inputs_can_proceed(monkeypatch):
    srgb, _ = profiles()
    monkeypatch.setattr(pi, "ImageCms", None)
    with pytest.raises(pi.ProductImageError, match="缺少 ICC"):
        pi.replace_background(encode(subject(), icc_profile=srgb), encode(backdrop()))
    with Image.open(BytesIO(pi.replace_background(encode(subject()), encode(backdrop())))) as result:
        assert result.getpixel((5, 4)) == (63, 168, 237)


def test_color_errors_and_mixed_profile_alpha_reach_authenticated_api(monkeypatch, tmp_path):
    import asyncio
    from base64 import b64encode

    import httpx
    from src import db, main

    monkeypatch.setattr(db, "DB", tmp_path / "color.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "synthetic-color-test")
    db.init()
    with db.db() as conn:
        pid = conn.execute("INSERT INTO projects(name,goal) VALUES('色彩测试','合成图')").lastrowid
    srgb, other = profiles()

    def b64(data):
        return b64encode(data).decode("ascii")

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://testserver") as client:
            client.headers["X-One-Token"] = "synthetic-color-test"
            route = f"/api/projects/{pid}/product-background"
            payload = {"product": b64(encode(subject(), icc_profile=other)),
                       "background": b64(encode(backdrop(), icc_profile=srgb))}
            response = await client.post(route, json=payload)
            assert response.status_code == 200
            with Image.open(BytesIO(response.content)) as result:
                assert result.info["icc_profile"] == other
                assert result.getpixel((5, 4)) == (63, 168, 237)    # alpha 255, untouched
                assert result.getpixel((5, 8)) == (110, 76, 116)    # alpha 128, over converted scene
                assert result.getpixel((0, 0)) == (192, 98, 130)    # alpha 0, scene only
            for side, bad, hint in (
                    ("product", encode(subject(), icc_profile=b"bad-source"), "ICC"),
                    ("background", encode(backdrop(), icc_profile=b"bad-scene"), "ICC"),
                    ("product", sixteen_bit_png(), "8 位")):
                response = await client.post(route, json={**payload, side: b64(bad)})
                assert response.status_code == 422 and hint in response.json()["detail"]
                assert "bad-" not in response.text

    asyncio.run(check())
    with db.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0] == 0


def test_plate_changes_only_donor_encoding_and_copies_exact_selected_pixels():
    srgb, other = profiles()
    empty = Image.new("RGB", (42, 35), (190, 28, 96))
    empty.paste((21, 120, 85), (10, 10, 22, 18))
    scene = Image.merge("RGB", tuple(reversed(empty.split())))
    expected = scene.copy()
    scene.paste((50, 75, 220), (8, 8, 24, 22))
    mask = Image.new("L", scene.size)
    mask.paste(255, (8, 8, 24, 22))
    repaired = cleanup_scene(encode(scene, icc_profile=other), encode(mask), method="plate",
                             repair_plate=encode(empty, icc_profile=srgb))
    with Image.open(BytesIO(repaired)) as actual:
        assert actual.info["icc_profile"] == other
        assert actual.tobytes() == expected.tobytes()
