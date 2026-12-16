"""Exercise the registered ONE OS routes against disposable SQLite; no lifespan."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import socket
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

from src import db, main


class SocialDraftTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(db, "DB", Path(temp.name) / "drafts.sqlite"))
        self.enterContext(patch.dict("os.environ", ONE_TOKEN="synthetic-social-test"))
        db.init()
        with db.db() as c:
            c.executemany("INSERT INTO projects(id,name,goal) VALUES (?, 'test', '')", [(1,), (2,)])
        self.network = self.enterContext(patch.object(
            socket.socket, "connect", side_effect=AssertionError("unexpected network connection")
        ))
        self.path = "/api/projects/1/social/drafts"
        self.body = {"account_ref": "demo.shop", "caption": "Shoe detail",
                     "platform": "tiktok", "idempotency_key": "local-retry-a",
                     "asset_id": self.upload(1)}
        self.addCleanup(self.network.assert_not_called)

    def call(self, url=None, body=None, *, auth=True, version=None):
        async def request():
            headers = {"X-One-Token": "synthetic-social-test"} if auth else {}
            if version is not None:
                headers["X-One-Draft-Version"] = version
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                         base_url="http://local.test", headers=headers) as client:
                if body is None:
                    return await client.get(url or self.path)
                return await client.post(url or self.path, json=body)
        return asyncio.run(request())

    def upload(self, project, raw=None):
        if raw is None:
            buf = BytesIO()
            Image.new("RGB", (2, 2), (32, 143, 211)).save(buf, format="PNG")
            raw = buf.getvalue()
        r = self.call(f"/api/projects/{project}/assets", {
            "name": "fixture.png", "content": base64.b64encode(raw).decode()})
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def test_registered_auth_readback_and_project_boundary(self):
        self.assertEqual(self.call(body=self.body, auth=False).status_code, 401)
        self.assertEqual(self.call(self.path + "/1").status_code, 404)
        created = self.call(body=self.body)
        self.assertEqual(created.status_code, 201, created.text)
        draft = created.json()
        self.assertEqual(draft["status"], "local_draft")
        self.assertFalse(draft["published"] or draft["submitted"] or draft["duplicate"])
        self.assertNotIn(self.body["idempotency_key"], created.text)
        url = self.path + "/" + str(draft["id"])
        self.assertEqual(self.call(url, auth=False).status_code, 401)
        self.assertEqual(self.call(url.replace("/1/", "/2/")).status_code, 404)
        self.assertEqual(self.call(url).json()["caption"], self.body["caption"])
        self.assertEqual(self.call(body={**self.body, "asset_id": self.upload(2)}).status_code, 404)
        self.assertEqual(self.call(body={**self.body, "publish": True}).status_code, 422)
        self.assertEqual(self.call(body={**self.body, "access_token": "not-a-key"}).status_code, 422)
        with db.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM n8n_runs").fetchone()[0], 0)
            events = c.execute("SELECT body FROM events WHERE project_id=1").fetchall()
            self.assertFalse(any(self.body["caption"] in e[0] or
                                 self.body["account_ref"] in e[0] for e in events))

    def test_recent_drafts_empty_requires_auth_and_never_initializes_storage(self):
        with db.db() as observer:
            version = observer.execute("PRAGMA data_version").fetchone()[0]
            self.assertEqual(self.call(auth=False).status_code, 401)
            absent = self.call(self.path.replace("/1/", "/99/"))
            self.assertEqual(absent.status_code, 404)
            self.assertEqual(absent.headers["cache-control"], "no-store")
            empty = self.call()
            self.assertEqual(empty.status_code, 200)
            self.assertEqual(empty.headers["cache-control"], "no-store")
            self.assertEqual(empty.json(), {"project_id": 1, "drafts": []})
            self.assertEqual(observer.execute("PRAGMA data_version").fetchone()[0], version)
            self.assertEqual(observer.execute(
                "SELECT count(*) FROM sqlite_master WHERE name LIKE 'social_draft%'"
            ).fetchone()[0], 0)
        missing_db = db.DB.parent / "missing.sqlite"
        with patch.object(db, "DB", missing_db):
            offline = self.call()
        self.assertEqual(offline.status_code, 503)
        self.assertEqual(offline.headers["cache-control"], "no-store")
        self.assertFalse(missing_db.exists())

    def test_recent_drafts_are_bounded_ordered_project_local_metadata(self):
        first = self.call(body=self.body)
        self.assertEqual(first.status_code, 201)
        original = first.json()["id"]
        foreign_path = self.path.replace("/1/", "/2/")
        foreign = self.call(foreign_path, {**self.body, "asset_id": self.upload(2),
                                           "account_ref": "other.test"})
        self.assertEqual(foreign.status_code, 201)
        foreign_id = foreign.json()["id"]

        shared_time, recent_time, foreign_time = (
            "2026-11-21 12:00:00", "2026-11-22 12:00:00", "2026-11-23 12:00:00")
        summary = {"project_id": 1, "platform": "tiktok", "account_ref": "demo.shop"}
        existing = {"id": original, "created": recent_time, **summary}
        with db.db() as c:
            c.executemany("UPDATE social_drafts SET created=? WHERE id=?",
                          [(recent_time, original), (foreign_time, foreign_id)])
            # A lower-ID real draft is newer. Among the other 23, same-second
            # rows prove deterministic ordering and the output cap.
            c.executemany("""
                INSERT INTO social_drafts(id,project_id,platform,account_ref,asset_id,caption,content_hash,created)
                VALUES(?,1,'tiktok','demo.shop',?,'private-caption',?,?)
            """, [(i, self.body["asset_id"], f"private-hash-{i}", shared_time) for i in range(10, 33)])
            # A legacy/reassigned source is not reachable to its old project.
            c.execute("""
                INSERT INTO social_drafts(id,project_id,platform,account_ref,asset_id,caption,content_hash,created)
                VALUES(99,1,'facebook','mismatched.project',?,'private-caption','private-hash-99',?)
            """, (foreign.json()["asset_id"], foreign_time))

        with db.db() as observer:
            version = observer.execute("PRAGMA data_version").fetchone()[0]
            after_reload = self.call(self.path + "?limit=200")
            self.assertEqual(after_reload.status_code, 200)
            self.assertEqual(after_reload.headers["cache-control"], "no-store")
            self.assertEqual(after_reload.json(), {"project_id": 1, "drafts": [
                existing, *({"id": i, "created": shared_time, **summary} for i in range(32, 13, -1))
            ]})
            separate = self.call(foreign_path)
            self.assertEqual(separate.status_code, 200)
            self.assertEqual(separate.json(), {"project_id": 2, "drafts": [{
                "id": foreign_id, "project_id": 2, "platform": "tiktok", "account_ref": "other.test",
                "created": foreign_time
            }]})
            self.assertEqual(observer.execute("PRAGMA data_version").fetchone()[0], version)

        detail = f"{self.path}/{original}"
        self.assertEqual(self.call(detail).json()["caption"], self.body["caption"])
        with db.db() as c:
            c.execute("UPDATE assets SET content=? WHERE id=?", (b"changed", self.body["asset_id"]))
        self.assertEqual(self.call().json(), after_reload.json())
        self.assertEqual(self.call(detail).status_code, 409)

    def test_download_binds_exact_bytes_to_viewed_draft(self):
        self.assertEqual(self.call(self.path + "/1/media", version="a" * 64).status_code, 404)
        draft = self.call(body=self.body).json()
        detail = f"{self.path}/{draft['id']}"
        version = self.call(detail).json()["media_version"]
        url = detail + "/media"
        with db.db() as observer:
            old = observer.execute("SELECT content FROM assets WHERE id=?", (draft["asset_id"],)).fetchone()[0]
            revision = observer.execute("PRAGMA data_version").fetchone()[0]
            self.assertEqual(self.call(url, auth=False, version=version).status_code, 401)
            self.assertEqual(self.call(url.replace("/1/", "/2/"), version=version).status_code, 404)
            self.assertEqual(self.call(url).status_code, 422)
            self.assertEqual(self.call(url, version="0" * 64).status_code, 409)
            response = self.call(url, version=version)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.content, old)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(response.headers["Content-Disposition"], "attachment; filename*=UTF-8''fixture.png")
            self.assertEqual(observer.execute("PRAGMA data_version").fetchone()[0], revision)
        with db.db() as c:
            c.execute("UPDATE assets SET content=? WHERE id=?", (b"changed", draft["asset_id"]))
        changed = self.call(url, version=version)
        self.assertEqual(changed.status_code, 409)
        self.assertNotIn(b"changed", changed.content)

    def test_identical_reupload_and_retry_after_reopen_reuse_one_draft(self):
        draft_id = self.call(body=self.body).json()["id"]
        db.init()  # fresh connections plus a repeat of startup migrations
        alias = {**self.body, "asset_id": self.upload(1), "idempotency_key": "second-attempt"}
        for requested in (self.body, alias):
            again = self.call(body=requested)
            self.assertEqual(again.status_code, 200, again.text)
            self.assertTrue(again.json()["duplicate"])
            self.assertEqual(again.json()["id"], draft_id)
            for field, value in (("caption","Changed"), ("platform","facebook"),
                                 ("account_ref","other")):
                self.assertEqual(self.call(body={**requested, field:value}).status_code, 409)
        with db.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM social_drafts").fetchone()[0], 1)
            for line in c.iterdump():
                self.assertNotIn(self.body["idempotency_key"], line)

    def test_account_platform_and_project_namespaces(self):
        first = self.call(body=self.body).json()["id"]
        for k,v in (("account_ref","other"), ("platform","facebook")):
            new = self.call(body={**self.body, k:v, "idempotency_key": k})
            self.assertEqual(new.status_code, 201)
            self.assertNotEqual(new.json()["id"], first)
        r = self.call(self.path.replace("/1/", "/2/"), {**self.body,"asset_id":self.upload(2)})
        self.assertEqual(r.status_code, 201)
        self.assertNotEqual(r.json()["id"], first)

    def test_simultaneous_retries_are_one_transaction(self):
        barrier = threading.Barrier(6)
        def post(i):
            barrier.wait(timeout=10)
            return self.call(body={**self.body, "idempotency_key": f"request-{i % 3}"})
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(post, range(6)))
        self.assertEqual(sorted(r.status_code for r in results), [200] * 5 + [201])
        self.assertEqual(len({r.json()["id"] for r in results}), 1)
        with db.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM social_drafts").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT count(*) FROM social_draft_requests").fetchone()[0], 3)
            self.assertEqual(c.execute("SELECT count(*) FROM events WHERE body LIKE '本地社交草稿%'").fetchone()[0], 1)

    def test_invalid_requests_and_emergency_stop_do_not_consume_key(self):
        bad = self.upload(1, b"not-an-image")
        for change in ({"asset_id": bad}, {"caption":"   "}, {"asset_id":True},
                       {"idempotency_key":""}, {"account_ref":"https://invalid.test"},
                       {"platform":"unknown"}):
            self.assertEqual(self.call(body={**self.body, **change}).status_code, 422)
        with db.db() as c:
            db.set_flag(c, "emergency_stop", "1")
        self.assertEqual(self.call(body=self.body).status_code, 409)
        with db.db() as c:
            db.set_flag(c, "emergency_stop", "0")
        self.assertEqual(self.call(body=self.body).status_code, 201)

    def test_failed_event_write_rolls_back_key_and_draft(self):
        with db.db() as c:
            c.execute("""CREATE TRIGGER fail_audit BEFORE INSERT ON events
                         BEGIN SELECT RAISE(ABORT, 'synthetic audit failure'); END""")
        failed = self.call(body=self.body)
        self.assertEqual(failed.status_code, 503)
        self.assertNotIn("synthetic audit failure", failed.text)
        with db.db() as c:
            c.execute("DROP TRIGGER fail_audit")
        self.assertEqual(self.call(body=self.body).status_code, 201)
        self.assertEqual(self.call(body=self.body).status_code, 200)

    def test_changed_or_reassigned_asset_cannot_be_read_as_original(self):
        prepared = self.call(body=self.body)
        self.assertEqual(prepared.status_code, 201)
        url = self.path + "/" + str(prepared.json()["id"])
        with db.db() as c:
            c.execute("UPDATE assets SET content=? WHERE id=?", (b"changed", self.body["asset_id"]))
        self.assertEqual(self.call(url).status_code, 409)
        with db.db() as c:
            c.execute("UPDATE assets SET project_id=2 WHERE id=?", (self.body["asset_id"],))
        self.assertEqual(self.call(url).status_code, 404)
        self.assertEqual(self.call(body=self.body).status_code, 404)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg + ffprobe required")
    def test_local_mp4_upload_and_draft_readback(self):
        clip = subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
            "color=c=blue:s=32x32:r=2:d=1", "-vcodec", "mpeg4", "-threads", "1",
            "-f", "mp4", "-movflags", "frag_keyframe+empty_moov", "pipe:1",
        ], check=True, capture_output=True, timeout=15).stdout
        uploaded = self.call("/api/projects/1/media", {
            "kind": "video", "name": "synthetic.mp4", "content": base64.b64encode(clip).decode()})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        video = {**self.body, "asset_id": uploaded.json()["id"]}
        r = self.call(body=video)
        self.assertEqual(r.status_code, 201, r.text)
        receipt = self.call(self.path + "/" + str(r.json()["id"]))
        self.assertEqual(receipt.json()["asset_id"], video["asset_id"])
        self.assertFalse(receipt.json()["published"] or receipt.json()["submitted"])
        media = self.call(self.path + "/" + str(r.json()["id"]) + "/media",
                          version=receipt.json()["media_version"])
        self.assertEqual(media.status_code, 200)
        self.assertEqual(media.content, clip)
        self.assertEqual(self.call(body=video).status_code, 200)

    def test_reassigned_asset_during_decode_is_rejected_before_save(self):
        from src import product_images
        decode = product_images._decode

        def reassign(raw):
            with db.db() as c:
                c.execute("UPDATE assets SET project_id=2 WHERE id=?", (self.body["asset_id"],))
            return decode(raw)

        with patch.object(product_images, "_decode", side_effect=reassign):
            self.assertEqual(self.call(body=self.body).status_code, 409)
        self.assertEqual(self.call(self.path + "/1").status_code, 404)

    def test_conflicting_simultaneous_retries_cannot_replace_a_draft(self):
        barrier = threading.Barrier(2)
        def create(caption):
            barrier.wait(timeout=10)
            return self.call(body={**self.body, "caption": caption})
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, conflict = sorted(pool.map(create, ["One", "Two"]), key=lambda r:r.status_code)
        self.assertEqual([first.status_code, conflict.status_code], [201, 409])
        stored = self.call(self.path + "/" + str(first.json()["id"]))
        self.assertEqual(stored.json()["caption"], first.json()["caption"])

    def test_manual_receipt_is_lazy_idempotent_and_read_only_on_get(self):
        draft = self.call(body=self.body).json()
        detail_url = f"{self.path}/{draft['id']}"
        manual_url = detail_url + "/manual-post"
        version = self.call(detail_url).json()["media_version"]
        payload = {"media_version": version}
        with db.db() as observer:
            revision = observer.execute("PRAGMA data_version").fetchone()[0]
            for result in (self.call(detail_url).json(), self.call().json()["drafts"][0]):
                self.assertNotIn("manual_posted_at", result)
            self.assertEqual(observer.execute("PRAGMA data_version").fetchone()[0], revision)
            self.assertFalse(observer.execute(
                "SELECT 1 FROM sqlite_master WHERE name='social_draft_manual_posts'"
            ).fetchone())

        first = self.call(manual_url, payload)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.headers["Cache-Control"], "no-store")
        receipt = first.json()
        timestamp = receipt["manual_posted_at"]
        self.assertRegex(timestamp, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(receipt, {"id": draft["id"], "project_id": 1, "manual_posted_at": timestamp,
                                   "status": "user_reported", "platform_verified": False})
        # Backdate to ensure a retry cannot replace the timestamp, even within
        # the same invocation second.
        with db.db() as c:
            c.execute("UPDATE social_draft_manual_posts SET manual_posted_at='2020-01-01 00:00:00'")
        receipt["manual_posted_at"] = "2020-01-01 00:00:00"
        self.assertEqual(self.call(manual_url, payload).json(), receipt)

        with db.db() as observer:
            revision = observer.execute("PRAGMA data_version").fetchone()[0]
            detail = self.call(detail_url).json()
            self.assertEqual(detail["status"], "local_draft")
            self.assertFalse(detail["submitted"] or detail["published"])
            self.assertEqual(detail["manual_posted_at"], receipt["manual_posted_at"])
            self.assertEqual(self.call().json()["drafts"][0]["manual_posted_at"], receipt["manual_posted_at"])
            self.assertEqual(self.call(self.path.replace("/1/", "/2/")).json()["drafts"], [])
            self.assertEqual(observer.execute("PRAGMA data_version").fetchone()[0], revision)
            self.assertEqual(observer.execute("SELECT count(*) FROM social_draft_manual_posts").fetchone()[0], 1)
            self.assertEqual(observer.execute("SELECT count(*) FROM n8n_runs").fetchone()[0], 0)

    def test_manual_receipt_rejects_bad_auth_path_version_stop_and_drift(self):
        self.assertEqual(self.call(self.path + "/1/manual-post", {"media_version": "0" * 64}).status_code, 404)
        draft = self.call(body=self.body).json()
        detail_url = f"{self.path}/{draft['id']}"
        manual_url = detail_url + "/manual-post"
        payload = {"media_version": self.call(detail_url).json()["media_version"]}
        self.assertEqual(self.call(manual_url, payload, auth=False).status_code, 401)
        self.assertEqual(self.call(manual_url.replace("/1/", "/2/"), payload).status_code, 404)
        for malformed in ({}, {"media_version": "A" * 64},
                          {"media_version": "a" * 65}, {**payload, "platform_verified": True}):
            self.assertEqual(self.call(manual_url, malformed).status_code, 422)
        self.assertEqual(self.call(manual_url, {"media_version": "0" * 64}).status_code, 409)
        with db.db() as c:
            db.set_flag(c, "emergency_stop", "1")
        self.assertEqual(self.call(manual_url, payload).status_code, 409)
        with db.db() as c:
            db.set_flag(c, "emergency_stop", "0")
            c.execute("UPDATE assets SET content=? WHERE id=?", (b"changed", draft["asset_id"]))
        self.assertEqual(self.call(manual_url, payload).status_code, 409)
        with db.db() as c:
            c.execute("UPDATE assets SET project_id=2 WHERE id=?", (draft["asset_id"],))
        self.assertEqual(self.call(manual_url, payload).status_code, 404)
        self.assertTrue(all("manual_posted_at" not in row for row in self.call().json()["drafts"]))
        with db.db() as c:
            self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='social_draft_manual_posts'").fetchone())

    def test_simultaneous_manual_reports_write_one_receipt(self):
        draft = self.call(body=self.body).json()
        detail_url = f"{self.path}/{draft['id']}"
        payload = {"media_version": self.call(detail_url).json()["media_version"]}
        barrier = threading.Barrier(4)
        def mark(_):
            barrier.wait(timeout=10)
            return self.call(detail_url + "/manual-post", payload)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(mark, range(4)))
        self.assertEqual([r.status_code for r in results], [200] * 4)
        self.assertTrue(all(r.json() == results[0].json() for r in results))
        with db.db() as c:
            self.assertEqual(c.execute("SELECT count(*) FROM social_draft_manual_posts").fetchone()[0], 1)
