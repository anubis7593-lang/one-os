from base64 import b64encode
from io import BytesIO

import anyio.to_thread
import httpx
import pytest


def test_replace_background_authenticated_local_route(monkeypatch, tmp_path):
    from src import db, main
    Image = pytest.importorskip("PIL.Image")
    monkeypatch.setattr(db, "DB", tmp_path / "test.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "synthetic-test-token")
    db.init()
    with db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES('合成图项目','测试')").lastrowid

    def encode(im):
        buf=BytesIO()
        im.save(buf, format="PNG")
        return b64encode(buf.getvalue()).decode("ascii")

    foreground=Image.new("RGBA",(7,7),(0,0,0,0))
    foreground.putpixel((3,3),(12,32,92,255))
    payload={"product":encode(foreground), "background":encode(Image.new("RGB",(7,7),(215,203,33)))}

    async def inline(fn,*args,**kwargs):
        return fn(*args)

    monkeypatch.setattr(anyio.to_thread, "run_sync", inline)

    async def check():
        transport=httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport,base_url="http://testserver") as client:
            url=f"/api/projects/{pid}/product-background"
            assert (await client.post(url,json=payload)).status_code==401
            client.headers["X-One-Token"]="synthetic-test-token"
            assert (await client.post("/api/projects/9999/product-background",json=payload)).status_code==404
            invalid=await client.post(url,json={**payload,"product":"%%%%"})
            assert invalid.status_code==422
            valid=await client.post(url,json=payload)
            assert valid.status_code==200,valid.text
            assert valid.headers["cache-control"]=="no-store"
            assert valid.headers["content-type"]=="image/png"
            with Image.open(BytesIO(valid.content)) as finished:
                assert finished.size==(7,7)
                assert finished.getpixel((3,3))==(12,32,92)
                assert finished.getpixel((0,0))==(215,203,33)
            busy=Image.new("RGB",(7,7),(215,203,33))
            busy.putpixel((2,3),(255,0,0))
            mask=Image.new("L",(7,7),0)
            mask.putpixel((2,3),255)
            cleaned=await client.post(url,json={**payload,"background":encode(busy),"cleanup_mask":encode(mask)})
            assert cleaned.status_code==200,cleaned.text
            with Image.open(BytesIO(cleaned.content)) as finished:
                assert finished.getpixel((2,3))==(215,203,33)  # masked old object removed
                assert finished.getpixel((3,3))==(12,32,92)   # opaque product unchanged
                assert finished.getpixel((0,0))==(215,203,33) # untouched backdrop
            mask.putpixel((2,3),127)
            invalid_mask=await client.post(url,json={**payload,"cleanup_mask":encode(mask)})
            assert invalid_mask.status_code==422
            flat=Image.new("RGB",(160,120),(215,203,33))
            occupied=flat.copy()
            occupied.paste((35,42,72),(35,42,125,82))
            full_product=Image.new("RGBA",(160,120),(0,0,0,0))
            full_product.paste((12,32,92,255),(72,55,88,65))
            full={"product":encode(full_product)}
            scene={**full,"background":encode(occupied)}
            unchanged=await client.post(url,json=scene)
            assert unchanged.status_code==200
            with Image.open(BytesIO(unchanged.content)) as same:
                assert same.getpixel((40,45))==(35,42,72)
            auto=await client.post(url,json={**scene,"cleanup_direction":"auto"})
            baseline=await client.post(url,json={**full,"background":encode(flat)})
            assert auto.status_code==200,auto.text
            assert baseline.status_code==200
            assert auto.content==baseline.content
            plate_mask=Image.new("L", flat.size)
            plate_mask.paste(255, (35,42,125,82))
            plate={**scene, "cleanup_direction": "plate", "cleanup_mask": encode(plate_mask),
                   "repair_plate": encode(flat)}
            result=await client.post(url,json=plate)
            assert result.status_code==200,result.text
            assert result.content==baseline.content
            with Image.open(BytesIO(result.content)) as output:
                assert output.getpixel((72,55))==(12,32,92)
            for invalid_plate in ({k:v for k,v in plate.items() if k!="repair_plate"},
                                  {k:v for k,v in plate.items() if k!="cleanup_mask"},
                                  {**plate,"cleanup_direction":"horizontal"},
                                  {**plate,"cleanup_direction":"auto"},
                                  {**plate,"repair_plate":"%%%%"},
                                  {**plate,"repair_plate":encode(Image.new("RGB",flat.size))}):
                assert (await client.post(url,json=invalid_plate)).status_code==422
            ambiguous=await client.post(url,json={**scene,"cleanup_direction":"auto","cleanup_mask":encode(mask)})
            assert ambiguous.status_code==422
            occupied.paste((35,42,72),(0,0,70,38))
            unsupported=await client.post(url,json={**full,"background":encode(occupied),"cleanup_direction":"auto"})
            assert unsupported.status_code==422 and unsupported.headers["content-type"].startswith("application/json")
    import asyncio
    asyncio.run(check())
    with db.db() as c:
        assert c.execute("SELECT COUNT(*) FROM assets").fetchone()[0]==0


def test_product_mask_selects_subject_independently_from_scene_repair(monkeypatch, tmp_path):
    """Complex input photo takes only reviewed pixels; two different mask roles."""
    from src import db, main
    import asyncio
    Image = pytest.importorskip("PIL.Image")
    monkeypatch.setattr(db, "DB", tmp_path / "product-mask.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "synthetic-source-mask")
    db.init()
    dims = (12, 10)
    subject = Image.new("RGB", dims, (100, 45, 80))
    for x in range(dims[0]):
        subject.putpixel((x, 0), (x * 17, 43, 12))
        subject.putpixel((x, 9), (237 - x * 13, 208, 212))
    subject.paste((12, 32, 92), (4, 3, 9, 7))
    selected = Image.new("L", dims, 0)
    selected.paste(255, (4, 3, 9, 7))
    backdrop = Image.new("RGB", dims, (220, 154, 41))
    backdrop.putpixel((2, 4), (255, 0, 0))
    old_objects = Image.new("L", dims, 0)
    old_objects.putpixel((2, 4), 255)

    def png(image):
        buf=BytesIO()
        image.save(buf,format="PNG")
        return b64encode(buf.getvalue()).decode("ascii")

    with db.db() as c:
        pid=c.execute("INSERT INTO projects(name,goal) VALUES('局部选区验收','无真实项目')").lastrowid

    async def check():
        transport=httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport,base_url="http://testserver") as c:
            c.headers["X-One-Token"]="synthetic-source-mask"
            url=f"/api/projects/{pid}/product-background"
            payload={"product":png(subject),"background":png(backdrop),"cleanup_mask":png(old_objects)}
            assert (await c.post(url,json=payload)).status_code==422
            result=await c.post(url,json={**payload,"product_mask":png(selected)})
            assert result.status_code==200, result.text
            assert result.headers["cache-control"]=="no-store"
            with Image.open(BytesIO(result.content)) as image:
                assert image.size==dims
                assert image.getpixel((4,3))==(12,32,92)
                assert image.getpixel((0,0))==(220,154,41)
                assert image.getpixel((2,4))==(220,154,41)
            for invalid in ("$$$$",png(Image.new("L",(1,1),0)),png(Image.new("RGB",dims,(255,0,0)))):
                reply=await c.post(url,json={**payload,"product_mask":invalid})
                assert reply.status_code==422 and reply.headers["content-type"].startswith("application/json")

    asyncio.run(check())
    with db.db() as c:
        assert c.execute("SELECT COUNT(*) FROM assets").fetchone()[0]==0


@pytest.mark.parametrize("reviewed_mask", [False, True])
def test_contact_shadow_is_local_and_leaves_every_covered_pixel_unchanged(monkeypatch, tmp_path, reviewed_mask):
    import asyncio
    from PIL import Image, ImageChops, ImageCms
    from src import db, main

    monkeypatch.setattr(db, "DB", tmp_path / "contact.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "synthetic-contact-shadow")
    db.init()
    with db.db() as conn:
        pid = conn.execute("INSERT INTO projects(name,goal) VALUES('contact','synthetic')").lastrowid

    size = (160, 104)
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    matte = Image.new("L", size)
    matte.paste(255, (18, 28, 65, 77))
    matte.paste(255, (92, 30, 140, 73))
    # Uncertain partial-coverage edge pixels lie in the prospective shadow.
    for x, y, opacity in ((26, 77, 1), (31, 77, 128), (33, 78, 254)):
        matte.putpixel((x, y), opacity)
    product = Image.new("RGB", size, (38, 73, 108))
    product.paste((189, 84, 50), (26, 48, 58, 53))
    product.paste((220, 231, 38), (108, 51, 132, 55))
    background = Image.new("RGB", size, (198, 201, 176))
    background.paste((168, 85, 196), (0, 2, 160, 20))
    expected = background.copy()
    expected.paste(product, mask=matte)

    def png(image, **options):
        buf = BytesIO()
        image.save(buf, format="PNG", **options)
        return buf.getvalue()

    def b64(raw):
        return b64encode(raw).decode("ascii")

    if not reviewed_mask:
        product.putalpha(matte)
    payload = {"product": b64(png(product, icc_profile=profile)),
               "background": b64(png(background, icc_profile=profile))}
    if reviewed_mask:
        payload["product_mask"] = b64(png(matte))

    async def check():
        with db.db() as observer:
            version = observer.execute("PRAGMA data_version").fetchone()[0]
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                         base_url="http://testserver",
                                         headers={"X-One-Token": "synthetic-contact-shadow"}) as client:
                route = f"/api/projects/{pid}/product-background"
                default = await client.post(route, json=payload)
                off = await client.post(route, json={**payload, "shadow_mode": "off"})
                assert default.status_code == off.status_code == 200
                assert default.content == off.content == png(expected, icc_profile=profile)
                contact = await client.post(route, json={**payload, "shadow_mode": "contact"})
                assert contact.status_code == 200
                assert contact.headers["cache-control"] == "no-store"
                with Image.open(BytesIO(contact.content)) as result:
                    assert result.info["icc_profile"] == profile
                    assert result.size == expected.size
                    diff = ImageChops.difference(result, expected)
                    covered = matte.point(lambda v: 255 if v else 0).convert("RGB")
                    assert not ImageChops.multiply(diff, covered).getbbox()
                    assert not diff.crop((65, 0, 92, size[1])).getbbox()
                    assert diff.getbbox() == (18, 73, 140, 80)
                    for at in ((43, 77), (116, 73)):
                        before, after = expected.getpixel(at), result.getpixel(at)
                        assert all(round(v * 0.87) <= u < v for u, v in zip(after, before))
                for invalid in ("auto", "CONTACT", 1, False, None):
                    rejected = await client.post(route, json={**payload, "shadow_mode": invalid})
                    assert rejected.status_code == 422
            assert observer.execute("PRAGMA data_version").fetchone()[0] == version

    asyncio.run(check())


def test_contact_shadow_declines_unprepared_or_geometry_without_floor(monkeypatch, tmp_path):
    import asyncio
    from PIL import Image
    from src import db, main

    monkeypatch.setattr(db, "DB", tmp_path / "no-contact.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "synthetic-no-shadow")
    db.init()
    with db.db() as conn:
        pid = conn.execute("INSERT INTO projects(name,goal) VALUES('no contact','synthetic')").lastrowid

    def b64(im):
        buf = BytesIO()
        im.save(buf, format="PNG")
        return b64encode(buf.getvalue()).decode("ascii")

    size = (80, 60)
    flat = Image.new("RGB", size, "white")
    opaque = flat.copy()
    opaque.paste((51, 28, 31), (25, 19, 45, 47))
    dot = Image.new("RGBA", size)
    dot.putpixel((36, 46), (51, 28, 31, 255))
    cropped = Image.new("RGBA", size)
    cropped.paste((51, 28, 31, 255), (9, 30, 71, 59))

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://testserver",
                                     headers={"X-One-Token": "synthetic-no-shadow"}) as client:
            route = f"/api/projects/{pid}/product-background"
            for subject, hint in ((opaque, "透明"), (dot, "鞋底边缘"), (cropped, "鞋底边缘")):
                payload = {"product": b64(subject), "background": b64(flat)}
                assert (await client.post(route, json=payload)).status_code == 200
                rejected = await client.post(route, json={**payload, "shadow_mode": "contact"})
                assert rejected.status_code == 422
                assert hint in rejected.json()["detail"]

    asyncio.run(check())


@pytest.mark.parametrize("reviewed", [False, True])
def test_product_translation_moves_exact_pixels_and_contact_shadow(monkeypatch, tmp_path, reviewed):
    import asyncio
    from PIL import Image, ImageChops, ImageCms
    from src import db, main

    monkeypatch.setattr(db, "DB", tmp_path / "position.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "synthetic-position")
    db.init()
    with db.db() as conn:
        pid = conn.execute("INSERT INTO projects(name,goal) VALUES('position','synthetic')").lastrowid

    size = (84, 72)
    matte = Image.new("L", size)
    matte.paste(255, (27, 18, 55, 35))
    matte.putpixel((36, 35), 123)
    matte.putpixel((38, 36), 1)
    product = Image.new("RGB", size, (32, 79, 112))
    product.paste((11, 20, 29), (27, 32, 55, 35))
    product.paste((243, 86, 51), (33, 23, 36, 25))
    scene = Image.new("RGB", size)
    scene.putdata([(100 + x, 78 + y, 132 + x // 4)
                   for y in range(size[1]) for x in range(size[0])])
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()

    def png(im, **kwargs):
        buf = BytesIO()
        im.save(buf, format="PNG", **kwargs)
        return buf.getvalue()

    def b64(im, **kwargs):
        return b64encode(png(im, **kwargs)).decode("ascii")

    if reviewed:
        # Raw photo has a different orientation. Both masks keep their own
        # coordinate space: product matte upright, repair mask on the scene.
        exif = Image.Exif()
        exif[274] = 6
        payload = {"product": b64(product.transpose(Image.Transpose.ROTATE_90),
                                  icc_profile=profile, exif=exif), "product_mask": b64(matte)}
        old_mark = (18, 7)
        broken_scene = scene.copy()
        broken_scene.putpixel(old_mark, (255, 0, 0))
        repair = Image.new("L", size)
        repair.putpixel(old_mark, 255)
        payload.update(background=b64(broken_scene, icc_profile=profile), cleanup_mask=b64(repair))
        dx, dy = -8, -6
    else:
        native = product.copy()
        native.putalpha(matte)
        payload = {"product": b64(native, icc_profile=profile),
                   "background": b64(scene, icc_profile=profile)}
        dx, dy = 5, 11

    def oracle(dx, dy):
        expected = scene.copy()
        for y in range(size[1]):
            for x in range(size[0]):
                a = matte.getpixel((x, y))
                if a:
                    pos = (x + dx, y + dy)
                    channels = zip(product.getpixel((x, y)), scene.getpixel(pos))
                    expected.putpixel(pos, tuple((f * a + b * (255 - a) + 127) // 255 for f, b in channels))
        return expected

    async def check():
        with db.db() as observer:
            version = observer.execute("PRAGMA data_version").fetchone()[0]
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                         base_url="http://testserver",
                                         headers={"X-One-Token": "synthetic-position"}) as client:
                route = f"/api/projects/{pid}/product-background"
                default = await client.post(route, json=payload)
                zero = await client.post(route, json={**payload, "offset_x": 0, "offset_y": 0})
                assert default.status_code == zero.status_code == 200
                assert default.content == zero.content == png(oracle(0, 0), icc_profile=profile)

                position = {**payload, "offset_x": dx, "offset_y": dy}
                moved = await client.post(route, json=position)
                assert moved.status_code == 200
                expected = oracle(dx, dy)
                assert moved.content == png(expected, icc_profile=profile)
                contact = await client.post(route, json={**position, "shadow_mode": "contact"})
                assert contact.status_code == 200
                with Image.open(BytesIO(contact.content)) as output:
                    assert output.info["icc_profile"] == profile
                    changes = ImageChops.difference(output, expected)
                    x0, y0, x1, y1 = changes.getbbox()
                    assert (x0, y0, x1, y1) == (27 + dx, 35 + dy, 55 + dx, 37 + dy)
                    moved_coverage = Image.new("L", size)
                    moved_coverage.paste(matte.point(lambda a: 255 if a else 0), (dx, dy))
                    assert not ImageChops.multiply(changes, moved_coverage.convert("RGB")).getbbox()
            assert observer.execute("PRAGMA data_version").fetchone()[0] == version

    asyncio.run(check())


def test_product_translation_rejects_clipping_and_noninteger_arguments(monkeypatch, tmp_path):
    import asyncio
    from PIL import Image
    from src import db, main

    monkeypatch.setattr(db, "DB", tmp_path / "position-validation.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "synthetic-position-validation")
    db.init()
    with db.db() as conn:
        pid = conn.execute("INSERT INTO projects(name,goal) VALUES('position validation','synthetic')").lastrowid

    def b64(im):
        buf = BytesIO()
        im.save(buf, format="PNG")
        return b64encode(buf.getvalue()).decode("ascii")

    size = (32, 32)
    scene = Image.new("RGB", size, "white")
    unprepared = scene.copy()
    unprepared.paste((12, 34, 56), (10, 10, 22, 22))
    native = Image.new("RGBA", size)
    native.paste((12, 34, 56, 255), (10, 10, 22, 22))
    fringe = [(4, 16), (27, 16), (16, 4), (16, 27)]
    for point in fringe:
        native.putpixel(point, (4, 11, 25, 1))

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://testserver",
                                     headers={"X-One-Token": "synthetic-position-validation"}) as client:
            route = f"/api/projects/{pid}/product-background"
            data = {"product": b64(native), "background": b64(scene)}
            for axis, sign in (("offset_x", -1), ("offset_x", 1), ("offset_y", -1), ("offset_y", 1)):
                on_edge = await client.post(route, json={**data, axis: 4 * sign})
                assert on_edge.status_code == 200
                with Image.open(BytesIO(on_edge.content)) as result:
                    i = {"offset_x": 0, "offset_y": 1}[axis]
                    point = [16, 16]
                    point[i] = 0 if sign < 0 else 31
                    assert result.getpixel(tuple(point)) == (254, 254, 254)
                clipped = await client.post(route, json={**data, axis: 5 * sign})
                assert clipped.status_code == 422 and "半透明边缘" in clipped.json()["detail"]

            for axis in ("offset_x", "offset_y"):
                for invalid in ("4", 4.0, 4.2, True, None, -4096, 4096):
                    rejected = await client.post(route, json={**data, axis: invalid})
                    assert rejected.status_code == 422
                    assert rejected.json()["detail"][0]["loc"] == ["body", axis]
                # Inclusive contract limit; validators accept it, the tiny
                # fixture canvas then rejects the actual placement.
                for limit in (-4095, 4095):
                    reply = await client.post(route, json={**data, axis: limit})
                    assert reply.status_code == 422 and "裁到" in reply.json()["detail"]

            original = {**data, "product": b64(unprepared)}
            assert (await client.post(route, json=original)).status_code == 200
            blocked = await client.post(route, json={**original, "offset_x": 1})
            assert blocked.status_code == 422 and "透明商品图" in blocked.json()["detail"]

    asyncio.run(check())
