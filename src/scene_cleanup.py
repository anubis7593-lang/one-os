"""Offline scene repair *before* product compositing.

No object detector or model. Auto only estimates a simple studio surface.
Manual interpolation estimates smooth surfaces; cloning
copies a user-chosen patch. Neither can recover unseen details of the original.
"""
import re
from io import BytesIO

from PIL import Image, ImageChops, ImageFilter, ImageOps

from .product_images import MAX_BYTES, ProductImageError, _decode, _scene_rgb

_RUN = re.compile(rb"\xff+")
_MAX_RUNS = 65_536  # Bound Python work even for a checkerboard selection.


class SceneCleanupError(ValueError):
    """Displayable error; never include input data in the message."""


def _selection(raw, size):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
        raise SceneCleanupError("请提供不超过 8 MiB 的黑白 PNG 蒙版。")
    try:
        with Image.open(BytesIO(raw), formats=("PNG",)) as im:
            # Check dimensions before allocating a decoded raster. A mask is
            # aligned to the visible scene, never stretched or thresholded.
            if sorted(im.size) != sorted(size) or getattr(im, "n_frames", 1) != 1:
                raise SceneCleanupError("蒙版须为与背景同尺寸的单帧 PNG。")
            # Pillow can open a 16-bit RGB PNG as RGB and truncate its low
            # bytes. Reject that depth instead of treating near-white as white.
            if raw[24:25] == b"\x10" or im.mode not in ("1", "L", "LA", "RGB", "RGBA", "P"):
                raise SceneCleanupError("请使用纯黑白 PNG 蒙版。")
            rgba = ImageOps.exif_transpose(im).convert("RGBA")
    except SceneCleanupError:
        raise
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError,
            Image.DecompressionBombError) as exc:
        raise SceneCleanupError("无法读取 PNG 蒙版。") from exc
    if rgba.size != size:
        raise SceneCleanupError("蒙版方向或尺寸与背景不一致。")
    colors = rgba.getcolors(2)
    if not colors or {c for _, c in colors} != {(0, 0, 0, 255), (255, 255, 255, 255)}:
        raise SceneCleanupError("蒙版必须同时包含纯黑保留区和纯白修复区，不能有半透明或杂色。")
    return rgba.getchannel("R")


def _interpolate(scene, mask):
    width, height = scene.size
    data = mask.tobytes()
    pixels = scene.load()
    count = 0
    for y in range(height):
        row = y * width
        for run in _RUN.finditer(data, row, row + width):
            count += 1
            if count > _MAX_RUNS:
                raise SceneCleanupError("蒙版过于零碎，请合并选区或改用取样。")
            left, right = run.start() - row - 1, run.end() - row
            if left < 0 or right >= width:
                raise SceneCleanupError("选区两侧须有未遮挡的背景，请换方向或改用取样。")
            # Both anchors are outside the mask, never a previous estimate.
            r, g, b = pixels[left, y]
            rr, gg, bb = pixels[right, y]
            d = right - left
            for x in range(left + 1, right):
                a, z = right - x, x - left
                pixels[x, y] = ((a*r + z*rr + d//2)//d,
                                (a*g + z*gg + d//2)//d,
                                (a*b + z*bb + d//2)//d)


def _clone(scene, mask, source):
    if (not isinstance(source, (tuple, list)) or len(source) != 2
            or not all(type(n) is int and n >= 0 for n in source)):
        raise SceneCleanupError("取样起点须为两个非负整数坐标。")
    x, y = source
    box = mask.getbbox()
    left, top, right, bottom = box
    donor = (x, y, x + right - left, y + bottom - top)
    if donor[2] > scene.width or donor[3] > scene.height:
        raise SceneCleanupError("取样区域超出背景范围。")
    if mask.crop(donor).getbbox():
        raise SceneCleanupError("取样区域须避开修复选区。")
    scene.paste(scene.crop(donor), box, mask.crop(box))


_AMBIGUOUS = "背景不符合中央单物、两侧干净的平整布景要求，请改用空景或黑白蒙版。"


def _auto_plate(scene, *, jpeg):
    """Opt-in removal of a *single central disturbance*, not shoe recognition.

    Estimate each row from the two edges. This preserves a horizontal table
    seam without inventing unseen texture. Reject clutter instead of picking
    a largest component and silently leaving other foreground/shadow behind.
    This cannot know whether an overlapping detail belongs to the object.
    """
    w, h = scene.size
    if min(w, h) < 48:
        raise SceneCleanupError(_AMBIGUOUS)
    left_edge = scene.crop((0, 0, 1, h))
    right_edge = scene.crop((w - 1, 0, w, h))
    # Extreme side-to-side changes are as likely to be props as a gradient.
    span = max(hi for _, hi in ImageChops.difference(left_edge, right_edge).getextrema())
    if span > 64:
        raise SceneCleanupError(_AMBIGUOUS)
    nearest = Image.Resampling.NEAREST
    plate = left_edge.resize(scene.size, nearest)
    if span:
        ramp = Image.frombytes("L", (w, 1), bytes(round(x * 255 / (w - 1)) for x in range(w)))
        plate.paste(right_edge.resize(scene.size, nearest), mask=ramp.resize(scene.size, nearest))
    r, g, b = ImageChops.difference(scene, plate).split()
    distance = ImageChops.lighter(ImageChops.lighter(r, g), b)
    del r, g, b
    # On exact flat rows even a one-level shadow matters. On gradients allow
    # one level for 8-bit quantization; tolerate three for JPEG artifacts.
    tolerance = 3 if jpeg else (1 if span else 0)
    mask = distance.point(lambda d: 255 if d > tolerance else 0)
    bounds = mask.getbbox()
    if not bounds:
        raise SceneCleanupError(_AMBIGUOUS)
    x0, y0, x1, y1 = bounds
    # Require clean sampling bands, a central subject, and enough contrast
    # to distinguish a substantial object from a mark, thin line or noise.
    if (min(x0, w - x1) < max(3, w // 14) or min(y0, h - y1) < max(3, h // 14)
            or not x0 < w // 2 < x1 or y0 >= h * .75 or y1 <= h * .30
            or x1 - x0 < w * .18 or y1 - y0 < h * .11):
        raise SceneCleanupError(_AMBIGUOUS)
    core = sum(distance.histogram()[28:])
    if not max(w * h * .025, (x1 - x0) * (y1 - y0) * .25) <= core <= w * h * .52:
        raise SceneCleanupError(_AMBIGUOUS)
    # One connected shape may have a heel and a tongue separated in a
    # single scanline. Flood whole runs rather than merging different objects
    # by distance. Reject isolated graphics or shadows that cannot be assigned.
    # JPEG ringing can break a foreground into nearby fragments. Group by
    # its 8x8 coding blocks only for the connectivity check; don't use those
    # blocks to paint or change the mask. Keep a one-pixel zero border.
    if jpeg:
        tiles = mask.reduce(8).point(lambda n: 255 if n else 0)
        occupancy = ImageOps.expand(tiles, border=1)
    else:
        occupancy = mask
    _check_connected(occupancy)
    scene.paste(plate, mask=mask)


def _check_connected(occupancy):
    w = occupancy.width
    data = bytearray(occupancy.tobytes())
    stack = [data.index(255)]
    visited = 0
    while stack:
        seed = stack.pop()
        if not data[seed]:
            continue
        visited += 1
        if visited > _MAX_RUNS:
            raise SceneCleanupError(_AMBIGUOUS)
        row = seed - seed % w
        # The caller guarantees a one-pixel minimum empty border.
        lo = data.rfind(b"\x00", row, seed) + 1
        hi = data.find(b"\x00", seed, row + w)
        data[lo:hi] = b"\x00" * (hi - lo)
        for step in (-w, w):
            stack.extend(run.start() for run in _RUN.finditer(data, lo + step, hi + step))
    if 255 in data:
        raise SceneCleanupError(_AMBIGUOUS)


_PLATE_MISMATCH = (
    "空景底图与选区周围的背景不一致，或可比背景不足。请使用同机位、同尺寸、同光线的空景照片，"
    "并让蒙版包含旧商品及其阴影，保留周围干净背景。"
)


def _copy_aligned_plate(scene, mask, raw):
    try:
        donor = _decode(raw)
        if donor.size != scene.size:
            raise SceneCleanupError("空景底图方向或尺寸与背景不一致，请使用同机位、同尺寸的照片。")
        if donor.getchannel("A").getextrema() != (255, 255):
            raise SceneCleanupError("空景底图必须完全不透明。")
        plate = _scene_rgb(donor, scene)
    except ProductImageError as exc:
        raise SceneCleanupError(f"空景底图：{exc}") from exc

    # Compare a three-pixel ring outside the mask in scene RGB coordinates.
    # This rejects visible seam mismatches, not unseen differences inside the
    # mask. No automatic alignment, warping or exposure correction is done.
    x0, y0, x1, y1 = mask.getbbox()
    box = (max(0, x0 - 3), max(0, y0 - 3), min(scene.width, x1 + 3), min(scene.height, y1 + 3))
    selection = mask.crop(box)
    ring = ImageChops.subtract(selection.filter(ImageFilter.MaxFilter(7)), selection)
    local_plate = plate.crop(box)
    delta = ImageChops.difference(scene.crop(box), local_plate)
    r, g, b = delta.split()
    histogram = ImageChops.lighter(ImageChops.lighter(r, g), b).histogram(mask=ring)
    count = sum(histogram)
    if (count < 16
            or sum(i * n for i, n in enumerate(histogram)) > count * 6
            or sum(histogram[16:]) * 20 > count):
        raise SceneCleanupError(_PLATE_MISMATCH)
    scene.paste(local_plate, box, selection)


def cleanup_scene(scene_bytes: bytes, mask_bytes: bytes | None, *,
                  method: str = "horizontal", source=None, repair_plate: bytes | None = None) -> bytes:
    """Return an RGB PNG, preserving all unselected decoded scene pixels.

    Auto requires mask_bytes=None. It removes the central color anomaly and
    connected shadow on a simple backdrop, without identifying object type.
    Preview before use; complex scenes require a user mask or empty frame.

    White selects the unwanted object (include any old shadow); black keeps
    the original. Horizontal and vertical sample the pixel immediately past
    each end of each selected run: leave clean background on both sides,
    not a foreground edge, logo or other object, or its color will bleed.
    For clone, source=(x, y) is the top-left of a clean, same-size donor
    rectangle for the selection's bounding box. Coordinates refer to the
    oriented image.
    Plate copies the same coordinates from a user-supplied aligned empty frame.
    Pass the result as the *background* to replace_background after preview.
    """
    if method == "auto" and mask_bytes is not None:
        raise SceneCleanupError("自动清景不能同时使用蒙版。")
    if method not in ("horizontal", "vertical", "clone", "auto", "plate"):
        raise SceneCleanupError("请选择自动清景、横向、纵向、取样或空景底图修复。")
    if method != "clone" and source is not None:
        raise SceneCleanupError("仅取样修复支持指定取样起点。")
    if method == "plate":
        if mask_bytes is None or repair_plate is None:
            raise SceneCleanupError("空景底图修复需要黑白蒙版和空景底图。")
    elif repair_plate is not None:
        raise SceneCleanupError("仅空景底图修复支持上传空景底图。")
    try:
        image = _decode(scene_bytes)
    except ProductImageError as exc:
        raise SceneCleanupError(str(exc)) from exc
    if image.getchannel("A").getextrema() != (255, 255):
        raise SceneCleanupError("请使用不透明背景图。")
    scene = image.convert("RGB")
    del image
    mask = None if method == "auto" else _selection(mask_bytes, scene.size)
    if method == "auto":
        _auto_plate(scene, jpeg=scene_bytes.startswith(b"\xff\xd8"))
    elif method == "plate":
        _copy_aligned_plate(scene, mask, repair_plate)
    elif method == "clone":
        _clone(scene, mask, source)
    elif method == "vertical":
        transpose = Image.Transpose.TRANSPOSE
        scene = scene.transpose(transpose)
        _interpolate(scene, mask.transpose(transpose))
        scene = scene.transpose(transpose)
    else:
        _interpolate(scene, mask)
    buf = BytesIO()
    scene.save(buf, format="PNG", icc_profile=scene.info.get("icc_profile"))
    return buf.getvalue()
