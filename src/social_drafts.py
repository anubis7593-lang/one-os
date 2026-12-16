"""Project-scoped social *drafts*, never a publisher or an authorization.

The owner supplies a non-secret local account alias, an uploaded asset, and a
caption. The only side effects are local SQLite writes. No remote client,
webhook, dispatch, schedule, model, publish flag or user credential is accepted.
Mount on ONE OS with dependencies=[Depends(auth)].
"""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import sqlite3
from typing import Annotated, Literal
from unicodedata import normalize
from urllib.parse import quote

from fastapi import APIRouter, Header, HTTPException, Path, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import db, product_images
from .media import VIDEO_MAX_BYTES
from .workflow import event


router = APIRouter(prefix="/api/projects/{p}/social/drafts")
_MAX_ID = 2**63 - 1
_RECENT_LIMIT = 20
_NO_STORE = {"Cache-Control": "no-store"}
RowID = Annotated[int, Path(gt=0, le=_MAX_ID)]


class LocalDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    platform: Literal["tiktok", "facebook", "instagram", "youtube"]
    account_ref: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
                             description="Non-secret, case-sensitive local account alias")
    asset_id: int = Field(gt=0, le=_MAX_ID)
    caption: str = Field(min_length=1, max_length=2200)
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")

    @field_validator("caption")
    @classmethod
    def valid_caption(cls, value):
        value = normalize("NFC", value.strip().replace("\r\n", "\n"))
        if not value or any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
            raise ValueError("请提供非空的有效文案")
        return value


class ManualPost(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    media_version: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


def _has_table(c, name):
    return c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


@contextmanager
def _database():
    try:
        with db.db() as connection:
            yield connection
    except (sqlite3.Error, OSError):
        # Roll back the whole transaction; don't expose DB internals to the client.
        raise HTTPException(503, "草稿存储暂不可用，请使用原请求编号重试") from None


def _init(c):
    # Do not use executescript here: it can commit the caller's transaction.
    c.execute("""
        CREATE TABLE IF NOT EXISTS social_drafts(
            id INTEGER PRIMARY KEY,
            project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            platform TEXT NOT NULL, account_ref TEXT NOT NULL,
            asset_id INTEGER NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
            caption TEXT NOT NULL, content_hash TEXT NOT NULL,
            created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(project_id, id), UNIQUE(project_id, content_hash)
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS social_draft_requests(
            project_id INTEGER NOT NULL, key_hash TEXT NOT NULL, draft_id INTEGER NOT NULL,
            PRIMARY KEY(project_id, key_hash),
            FOREIGN KEY(project_id, draft_id) REFERENCES social_drafts(project_id, id)
                ON DELETE CASCADE
        )
    """)


def _content_hash(platform, account, caption, raw):
    # Identical bytes re-uploaded with a new filename or asset ID are the same
    # draft. This is byte-level dedupe, not semantic or perceptual similarity.
    values = [platform, account, caption, sha256(raw).hexdigest()]
    return sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _read(c, project_id, draft_id, *, mode="metadata"):
    row = c.execute("""
        SELECT d.id,d.project_id,d.platform,d.account_ref,d.asset_id,
               d.caption,d.created,d.content_hash,a.content,a.name AS asset_name
        FROM social_drafts d JOIN assets a
          ON a.id=d.asset_id AND a.project_id=d.project_id
        JOIN projects p ON p.id=d.project_id
        WHERE d.project_id=? AND d.id=?
    """, (project_id, draft_id)).fetchone()
    if not row:
        raise HTTPException(404, "草稿不存在或不可访问", headers=_NO_STORE)
    result = dict(row)
    raw, name, expected = result.pop("content"), result.pop("asset_name"), result.pop("content_hash")
    if not 0 < len(raw) <= VIDEO_MAX_BYTES or _content_hash(
        row["platform"], row["account_ref"], row["caption"], raw
    ) != expected:
        raise HTTPException(409, "草稿素材已变化，不能按原稿重放", headers=_NO_STORE)
    if mode == "attachment":
        return raw, name, expected
    if mode == "detail":
        result["media_version"] = expected
        if _has_table(c, "social_draft_manual_posts"):
            receipt = c.execute("""
                SELECT manual_posted_at FROM social_draft_manual_posts
                WHERE project_id=? AND draft_id=? AND media_version=?
            """, (project_id, draft_id, expected)).fetchone()
            if receipt:
                result["manual_posted_at"] = receipt["manual_posted_at"]
    return {**result, "status": "local_draft", "submitted": False, "published": False}


@router.get("")
def list_drafts(p: RowID, response: Response):
    """List a project's recent draft metadata; opening still checks the fingerprint."""
    response.headers.update(_NO_STORE)
    try:
        # Never create a file/schema or initialize tables on list, even if the
        # service is partly initialized. All checks share one read snapshot.
        path = db.DB.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(path, uri=True, timeout=15)) as c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN")
            if not c.execute("SELECT 1 FROM projects WHERE id=?", (p,)).fetchone():
                raise HTTPException(404, "项目不存在", headers=_NO_STORE)
            rows = []
            if _has_table(c, "social_drafts"):
                has_receipts = _has_table(c, "social_draft_manual_posts")
                timestamp = ", m.manual_posted_at" if has_receipts else ""
                join = """
                    LEFT JOIN social_draft_manual_posts m
                      ON m.project_id=d.project_id AND m.draft_id=d.id
                      AND m.media_version=d.content_hash
                """ if has_receipts else ""
                rows = c.execute(f"""
                    SELECT d.id,d.project_id,d.platform,d.account_ref,d.created{timestamp}
                    FROM social_drafts d
                    JOIN assets a ON a.id=d.asset_id AND a.project_id=d.project_id
                    {join}
                    WHERE d.project_id=?
                    ORDER BY d.created DESC,d.id DESC
                    LIMIT ?
                """, (p, _RECENT_LIMIT)).fetchall()
            return {"project_id": p, "drafts": [
                {key: row[key] for key in row.keys() if key != "manual_posted_at" or row[key] is not None}
                for row in rows
            ]}
    except (sqlite3.Error, OSError):
        raise HTTPException(503, "草稿存储暂不可用，请稍后刷新", headers=_NO_STORE) from None


@contextmanager
def _read_only_database():
    try:
        path = db.DB.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(path, uri=True, timeout=15)) as c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN")
            yield c
    except (sqlite3.Error, OSError):
        raise HTTPException(503, "草稿存储暂不可用，请稍后刷新", headers=_NO_STORE) from None


def _check_draft_table(c):
    if not _has_table(c, "social_drafts"):
        raise HTTPException(404, "草稿不存在或不可访问", headers=_NO_STORE)


@router.get("/{draft_id}")
def read_draft(p: RowID, draft_id: RowID, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with _read_only_database() as c:
        _check_draft_table(c)
        return _read(c, p, draft_id, mode="detail")


@router.get("/{draft_id}/media")
def download_draft_media(p: RowID, draft_id: RowID, draft_version: Annotated[
    str, Header(alias="X-One-Draft-Version", pattern=r"^[0-9a-f]{64}$")
]):
    """Return only the exact bytes matched to the displayed project draft."""
    with _read_only_database() as c:
        _check_draft_table(c)
        raw, filename, actual_version = _read(c, p, draft_id, mode="attachment")
        if draft_version != actual_version:
            raise HTTPException(409, "草稿素材已变化，不能按原稿重放", headers=_NO_STORE)
    return Response(raw, media_type="application/octet-stream", headers={
        **_NO_STORE,
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/{draft_id}/manual-post")
def mark_manual_post(p: RowID, draft_id: RowID, body: ManualPost, response: Response):
    """Record the user's assertion locally; never confirm or perform a platform action."""
    response.headers.update(_NO_STORE)
    with _database() as c:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM system_flags WHERE key='emergency_stop' AND value!='0'").fetchone():
            raise HTTPException(409, "紧急停止中，不记录手动发布", headers=_NO_STORE)
        _check_draft_table(c)
        _, _, version = _read(c, p, draft_id, mode="attachment")
        if version != body.media_version:
            raise HTTPException(409, "草稿素材版本不一致，请重新打开草稿", headers=_NO_STORE)

        # Lazy migration preserves old databases without writes from either GET.
        c.execute("""
            CREATE TABLE IF NOT EXISTS social_draft_manual_posts(
                project_id INTEGER NOT NULL, draft_id INTEGER NOT NULL,
                media_version TEXT NOT NULL,
                manual_posted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(project_id, draft_id),
                FOREIGN KEY(project_id, draft_id) REFERENCES social_drafts(project_id, id)
                    ON DELETE CASCADE
            )
        """)
        c.execute("""
            INSERT INTO social_draft_manual_posts(project_id,draft_id,media_version)
            VALUES(?,?,?) ON CONFLICT(project_id,draft_id) DO NOTHING
        """, (p, draft_id, version))
        receipt = c.execute("""
            SELECT manual_posted_at,media_version FROM social_draft_manual_posts
            WHERE project_id=? AND draft_id=?
        """, (p, draft_id)).fetchone()
        if receipt["media_version"] != version:
            raise HTTPException(409, "草稿已有不同版本的手动发布记录", headers=_NO_STORE)
        return {"id": draft_id, "project_id": p, "manual_posted_at": receipt["manual_posted_at"],
                "status": "user_reported", "platform_verified": False}


@router.post("", status_code=201)
def prepare_draft(p: RowID, body: LocalDraft, response: Response):
    """Save a local draft or return the existing copy; never contact a platform."""
    response.headers["Cache-Control"] = "no-store"
    key = sha256(body.idempotency_key.encode()).hexdigest()
    with _database() as c:
        # Decode outside the write lock so an image does not block the task queue.
        asset = c.execute("""
            SELECT a.content, a.kind FROM assets a JOIN projects p ON p.id=a.project_id
            WHERE a.project_id=? AND a.id=?
        """, (p, body.asset_id)).fetchone()
        if not asset:
            raise HTTPException(404, "素材不存在或不可访问")
        raw = asset["content"]
        if asset["kind"] == "video":
            # Only the typed media upload route assigns this after ffprobe.
            if not 0 < len(raw) <= VIDEO_MAX_BYTES:
                raise HTTPException(422, "视频无效")
        elif asset["kind"] in ("file", "image"):
            # Generic project upload allows arbitrary bytes; never trust suffixes.
            try:
                product_images._decode(raw).close()
            except product_images.ProductImageError as exc:
                raise HTTPException(422, str(exc)) from None
        else:
            raise HTTPException(422, "素材类型不支持")
        fingerprint = _content_hash(body.platform, body.account_ref, body.caption, raw)
        # Serialize lookup + insert + audit across processes and threads. Recheck
        # the exact source after acquiring the lock, including project ownership.
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM system_flags WHERE key='emergency_stop' AND value!='0'").fetchone():
            raise HTTPException(409, "紧急停止中，不创建草稿")
        if not c.execute("""
            SELECT 1 FROM assets JOIN projects ON projects.id=assets.project_id
            WHERE assets.project_id=? AND assets.id=? AND assets.kind=? AND assets.content=?
        """, (p, body.asset_id, asset["kind"], raw)).fetchone():
            raise HTTPException(409, "素材已变化，请重新核对")
        _init(c)
        previous = c.execute("""
            SELECT d.id, d.content_hash FROM social_draft_requests r
            JOIN social_drafts d ON d.project_id=r.project_id AND d.id=r.draft_id
            WHERE r.project_id=? AND r.key_hash=?
        """, (p, key)).fetchone()
        if previous and previous["content_hash"] != fingerprint:
            raise HTTPException(409, "同一请求编号不能用于不同草稿")
        existing = previous or c.execute(
            "SELECT id FROM social_drafts WHERE project_id=? AND content_hash=?",
            (p, fingerprint)).fetchone()
        if existing:
            draft_id = existing["id"]
            response.status_code = 200
        else:
            draft_id = c.execute("""
                INSERT INTO social_drafts(project_id, platform, account_ref, asset_id, caption, content_hash)
                VALUES(?,?,?,?,?,?)
            """, (p, body.platform, body.account_ref, body.asset_id, body.caption, fingerprint)).lastrowid
            event(c, p, f"本地社交草稿 #{draft_id} 已保存（未提交平台、未发布）")
        if not previous:
            c.execute("INSERT INTO social_draft_requests(project_id,key_hash,draft_id) VALUES(?,?,?)",
                      (p, key, draft_id))
        return {**_read(c, p, draft_id), "duplicate": bool(existing)}
