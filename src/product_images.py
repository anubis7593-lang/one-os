"""Local product compositing. Only the background is scaled or cropped."""
import re
from array import array
from collections.abc import Iterable, Iterator
from io import BytesIO
from typing import Literal

from PIL import Image, ImageChops, ImageOps

try:
    from PIL import ImageCms
except ImportError:  # Untagged images do not require LittleCMS.
    ImageCms = None

MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 6_000_000
MAX_EDGE = 4096
_MAX_OFFSET = 4095  # Keep in sync with ProductBackground's native-pixel contract.
_ZERO_RUNS = re.compile(rb"\x00+")


class ProductImageError(ValueError):
    """A safe, user-facing failure; never include image data in errors."""


def _checked_profile(image: Image.Image) -> bytes | None:
    """Retain only bounded matrix RGB ICC data. Fail closed on bad tags."""
    if "icc_profile" not in image.info:
        return None
    raw = image.info["icc_profile"]
    if (image.mode not in ("RGB", "RGBA", "P") or not isinstance(raw, bytes)
            or not 132 <= len(raw) <= 256 * 1024 or int.from_bytes(raw[:4], "big") != len(raw)
            or raw[36:40] != b"acsp" or raw[16:24] != b"RGB XYZ "
            or raw[12:16] not in (b"mntr", b"scnr", b"spac")):
        raise ProductImageError("ICC 色彩配置无效、超过 256 KiB 或并非支持的 RGB 配置。")
    if ImageCms is None:
        raise ProductImageError("本地缺少 ICC 色彩管理组件，无法可靠合成。")
    try:
        profile = ImageCms.ImageCmsProfile(BytesIO(raw))
        if not profile.profile.is_matrix_shaper:
            raise ProductImageError("仅支持矩阵型 RGB ICC 色彩配置。")
        # A readable header alone does not guarantee a working color transform.
        ImageCms.buildTransformFromOpenProfiles(profile, ImageCms.createProfile("sRGB"), "RGB", "RGB")
    except (ImportError, OSError, TypeError, OverflowError, ImageCms.PyCMSError) as exc:
        raise ProductImageError("无法安全读取 ICC 色彩配置。") from exc
    return raw


def _scene_rgb(scene: Image.Image, product: Image.Image) -> Image.Image:
    """Change the background's encoding, never the product's. Untagged = assumed sRGB."""
    source, target = scene.info.get("icc_profile"), product.info.get("icc_profile")
    rgb = scene.convert("RGB")
    if source != target:
        # Both inputs passed _checked_profile; differing tags require LittleCMS.
        def profile(raw):
            return (ImageCms.ImageCmsProfile(BytesIO(raw)) if raw is not None
                    else ImageCms.createProfile("sRGB"))

        try:
            rgb = ImageCms.profileToProfile(
                rgb, profile(source), profile(target), outputMode="RGB",
                renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
            )
        except (ImportError, OSError, TypeError, ValueError, OverflowError, ImageCms.PyCMSError) as exc:
            raise ProductImageError("背景不能可靠转换为商品的 ICC 色彩空间。") from exc
    # Never inherit the scene's tag or a reserialized profile in the final PNG.
    rgb.info.clear()
    return rgb


def _decode(raw: bytes) -> Image.Image:
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
        raise ProductImageError("请提供不超过 8 MiB 的非空图片。")
    try:
        with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as im:
            w, h = im.size
            if max(w, h) > MAX_EDGE or w * h > MAX_PIXELS:
                raise ProductImageError(f"图片尺寸 {w}×{h} 超过上限（600 万像素，长边最多 4096）。")
            if getattr(im, "n_frames", 1) != 1:
                raise ProductImageError("不支持多帧图片。")
            # Pillow reports RGB even for 16-bit RGB PNG before silently discarding low bits.
            if ((im.format == "PNG" and raw[24:25] == b"\x10")
                    or im.mode not in ("RGB", "RGBA", "L", "LA", "P")):
                raise ProductImageError("请提供 8 位 RGB、灰度或索引色图片。")
            image = ImageOps.exif_transpose(im).convert("RGBA")
            profile = _checked_profile(im)
            image.info.clear()
            if profile is not None:
                image.info["icc_profile"] = profile
            return image
    except ProductImageError:
        raise
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError, IndexError,
            Image.DecompressionBombError) as exc:
        raise ProductImageError("图片损坏或格式不支持，请使用 PNG、JPEG 或 WebP。") from exc


def _border_matte(mask: Image.Image) -> Image.Image:
    """Flood whole horizontal runs, not a Python set of pixel coordinates.

    Input: 0 for matches, 255 for other pixels. Each visited run is marked
    1 in full, so its original bounds can only be a 255 or a row boundary.
    A diagonal contact is not a bridge into an enclosed highlight.
    """
    w, h = mask.size
    pixels = bytearray(mask.tobytes())
    todo = array("I", [0])
    removed = 0
    while todo:
        seed = todo.pop()
        if pixels[seed]:
            continue
        row = seed - seed % w
        left = max(row, pixels.rfind(b"\xff", row, seed) + 1)
        right = pixels.find(b"\xff", seed, row + w)
        if right < 0:
            right = row + w
        pixels[left:right] = b"\x01" * (right - left)
        removed += right - left
        for step in (-w, w):
            if 0 <= row + step < w * h:
                for run in _ZERO_RUNS.finditer(pixels, left + step, right + step):
                    todo.append(run.start())
    if not w * h * 0.05 <= removed <= w * h * 0.985:
        raise ProductImageError("无法可靠区分商品和背景，请上传透明 PNG。")
    visited = Image.frombytes("L", mask.size, bytes(pixels))
    return visited.point(lambda x: 0 if x == 1 else 255)


def _matte(product: Image.Image) -> Image.Image:
    alpha = product.getchannel("A")
    lo, hi = alpha.getextrema()
    if hi != 255:
        raise ProductImageError("缺少不透明商品区域。")
    if lo == 0:
        return alpha
    if lo != 255:
        raise ProductImageError("请提供已抠好的透明 PNG。")
    rgb = product.convert("RGB")
    diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, rgb.getpixel((0, 0))))
    box = diff.getbbox()
    w, h = rgb.size
    if not box or box[0] == 0 or box[1] == 0 or box[2] == w or box[3] == h:
        raise ProductImageError("未检测到完整纯色边框，请上传透明 PNG。")
    red, green, blue = diff.split()
    mask = ImageChops.lighter(ImageChops.lighter(red, green), blue).point(
        lambda x: 255 if x else 0
    )
    del rgb, diff, red, green, blue
    return _border_matte(mask)


def _reviewed_matte(product: Image.Image, raw: bytes) -> Image.Image:
    """Read a reviewed coverage map, never infer edges or edit source RGB.

    Opaque grey values are literal 0–255 coverage (white keeps, black removes).
    A mask cannot create opacity missing from the source. Cap rather than
    multiply so matching antialiased edges are not attenuated a second time.
    """
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
        raise ProductImageError("商品蒙版须为不超过 8 MiB 的非空 PNG。")
    # Pillow.verify() stops at the IEND tag and accepts a truncated final CRC.
    if not raw.endswith(b"\x00\x00\x00\x00IEND\xae\x42\x60\x82"):
        raise ProductImageError("商品蒙版须为完整的无损 PNG。")
    try:
        with Image.open(BytesIO(raw), formats=("PNG",)) as im:
            # Only orientation can swap axes. Check against the already
            # bounded product before any full-resolution mask allocation.
            if sorted(im.size) != sorted(product.size) or getattr(im, "n_frames", 1) != 1:
                raise ProductImageError("商品蒙版必须是与商品正向尺寸一致的单帧 PNG。")
            # Pillow can decode 16-bit RGB PNG as 8-bit, silently losing alpha precision.
            if (raw[24:25] not in (b"\x01", b"\x08")
                    or im.mode not in ("1", "L", "LA", "P", "RGB", "RGBA")):
                raise ProductImageError("商品蒙版请使用 8 位灰度或纯黑白 PNG。")
            im.verify()
        with Image.open(BytesIO(raw), formats=("PNG",)) as im:
            mask = ImageOps.exif_transpose(im).convert("RGBA")
    except ProductImageError:
        raise
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError,
            Image.DecompressionBombError) as exc:
        raise ProductImageError("无法读取商品蒙版，请使用无损灰度 PNG。") from exc
    if mask.size != product.size:
        raise ProductImageError("商品蒙版方向或尺寸与商品图不一致。")
    r, g, b, a = mask.split()
    if (a.getextrema() != (255, 255) or ImageChops.difference(r, g).getbbox()
            or ImageChops.difference(r, b).getbbox()):
        raise ProductImageError("商品蒙版不能包含彩色或透明像素，请用灰度表示保留程度。")
    if r.getextrema() != (0, 255):
        raise ProductImageError("商品蒙版须同时包含白色保留区和黑色去除区。")
    coverage = ImageChops.darker(r, product.getchannel("A"))
    if coverage.getextrema()[1] != 255:
        raise ProductImageError("商品蒙版未保留任何完全不透明的商品像素。")
    return coverage


def _runs(flags: Iterable[bool]) -> Iterator[tuple[int, int]]:
    """Yield half-open runs. In particular, never smooth across a missing column."""
    start = stop = 0
    for i, on in enumerate(flags):
        if on:
            if start == stop:
                start = i
            stop = i + 1
        elif start < stop:
            yield start, stop
            start = stop
    if start < stop:
        yield start, stop


def _paint_contact_shadow(backdrop: Image.Image, matte: Image.Image) -> None:
    """A shallow floor hint for a clear downward sole. Not scene-light estimation."""
    w, h = matte.size
    x0, y0, x1, y1 = matte.getbbox()  # A valid matte always retains opaque pixels.
    pixels = matte.tobytes()
    min_solid = max(3, min(8, (y1 - y0) // 24))

    def solid_bottom(x):
        # Do not let one antialiased or disconnected speck choose the floor.
        streak = 0
        for y in range(y1 - 1, y0 - 1, -1):
            streak = streak + 1 if pixels[y * w + x] >= 240 else 0
            if streak == min_solid:
                return y + streak - 1
        return -1

    bottoms = [solid_bottom(x) for x in range(x0, x1)]
    shadow = Image.new("L", matte.size)
    shade = shadow.load()
    ambiguous = "无法判断清晰的近地鞋底边缘，请使用鞋底朝下的商品图并在下方留白，或关闭接触阴影。"
    for left, right in _runs(y != -1 for y in bottoms):
        width = right - left
        if width < 8:
            continue  # Small detached flecks cannot define a usable floor.
        floor = max(bottoms[left:right])
        tolerance = max(1, min(8, (y1 - y0) // 55))
        depth = min(32, max(2, min(width, y1 - y0) // 14), h - floor - 1)
        if depth < 2:
            raise ProductImageError(ambiguous)

        runs = [(a, b) for a, b in _runs(y >= floor - tolerance for y in bottoms[left:right])
                if b - a >= 6]
        if sum(b - a for a, b in runs) < max(6, width // 6):
            raise ProductImageError(ambiguous)
        visible = False
        for a, b in runs:
            feather = max(2, min(12, (b - a) // 4))
            for offset in range(a, b):
                i = left + offset
                x, bottom = x0 + i, bottoms[i]
                fade = min(feather, offset - a + 1, b - offset) / feather
                for d in range(1, depth + 1):
                    y = bottom + d
                    # Even tiny alpha mixes in the unshadowed background, so
                    # adding a shadow can never change the baseline RGB there.
                    if not pixels[y * w + x]:
                        opacity = round(32 * fade * ((depth - d + 1) / depth) ** 2)
                        if opacity:
                            shade[x, y] = opacity
                            visible = True
        if not visible:
            raise ProductImageError(ambiguous)

    box = shadow.getbbox()
    if not box:
        raise ProductImageError(ambiguous)
    original = backdrop.crop(box)
    darkened = original.copy()
    darkened.paste((0, 0, 0), mask=shadow.crop(box))
    if not ImageChops.difference(original, darkened).getbbox():
        raise ProductImageError("背景接触处太暗，无法添加可见的接触阴影，请关闭接触阴影。")
    backdrop.paste(darkened, box)


def replace_background(product_bytes: bytes, background_bytes: bytes, *,
                       product_mask: bytes | None = None,
                       shadow_mode: Literal["off", "contact"] = "off",
                       offset_x: int = 0, offset_y: int = 0) -> bytes:
    """Return an RGB PNG at the oriented product resolution; never redraw the shoe.

    The supplied scene must already be empty. No detection or reconstruction of
    other objects. Fully opaque retained pixels preserve their decoded RGB;
    antialiased alpha pixels naturally mix with the new background. Only
    the background is converted to the product ICC color space. Untagged
    images are treated as sRGB; actual display colors can vary. For a
    complex source photograph, an optional reviewed product mask overrides
    the border heuristic. This mask does not select objects in the scene.
    Contact is opt-in, needs a prepared subject, and only darkens nearby
    background pixels (the RGB at every nonzero matte sample is unchanged).
    Prepared subjects may also move by integer output pixels, right/down
    positive, without scaling, interpolation, or trimming covered pixels.
    """
    if shadow_mode not in ("off", "contact"):
        raise ProductImageError("阴影模式仅支持 off（关闭）或 contact（接触阴影）。")
    if any(type(n) is not int or abs(n) > _MAX_OFFSET for n in (offset_x, offset_y)):
        raise ProductImageError("商品位置偏移须为 -4095 到 4095 的整数像素。")
    moving = bool(offset_x or offset_y)
    product = _decode(product_bytes)
    if ((moving or shadow_mode == "contact") and product_mask is None
            and product.getchannel("A").getextrema() != (0, 255)):
        if moving:
            raise ProductImageError("移动商品需要已抠好的透明商品图，或已确认的手工商品蒙版。")
        raise ProductImageError("接触阴影需要已抠好的透明商品图，或已确认的手工商品蒙版。")
    matte = _matte(product) if product_mask is None else _reviewed_matte(product, product_mask)
    if moving:
        # The validated matte has at least one solid pixel. getbbox includes
        # every nonzero sample, not just the opaque part of the silhouette.
        source_box = matte.getbbox()
        assert source_box is not None
        x0, y0, x1, y1 = source_box
        destination = (x0 + offset_x, y0 + offset_y, x1 + offset_x, y1 + offset_y)
        left, top, right, bottom = destination
        if left < 0 or top < 0 or right > product.width or bottom > product.height:
            raise ProductImageError("移动后会裁到商品像素（含半透明边缘），请缩小偏移量。")

    scene = _decode(background_bytes)
    if scene.getchannel("A").getextrema() != (255, 255):
        raise ProductImageError("请使用不透明背景图。")
    backdrop = ImageOps.fit(_scene_rgb(scene, product), product.size,
                            method=Image.Resampling.LANCZOS)
    if moving:
        # Move the RGB patch and its coverage by the same integer rectangle.
        # Paste blends fractional coverage over the NEW background location.
        patch_mask = matte.crop(source_box)
        if shadow_mode == "contact":
            moved_matte = Image.new("L", matte.size)
            moved_matte.paste(patch_mask, destination)
            _paint_contact_shadow(backdrop, moved_matte)
        backdrop.paste(product.crop(source_box).convert("RGB"), destination, patch_mask)
    else:
        if shadow_mode == "contact":
            _paint_contact_shadow(backdrop, matte)
        backdrop.paste(product.convert("RGB"), mask=matte)
    buf = BytesIO()
    backdrop.save(buf, format="PNG", icc_profile=product.info.get("icc_profile"))
    return buf.getvalue()
