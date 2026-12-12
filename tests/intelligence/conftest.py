"""智能体推荐、AI 助手、敏感词过滤与后台数据大屏测试固件。"""
from __future__ import annotations

import io
import json
import re
import struct
import uuid
import zlib
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import pytest
from album import create_app
from album.auth import hash_password
from album.models import Comment, Media, Rating, User, Work, db
from album.work import replace_tags
from flask import Flask
from flask.testing import FlaskClient

START = datetime(2026, 12, 12, 8, 0, 0, tzinfo=UTC)
PASSWORD = "Student1234"
ADMIN_PASSWORD = "Admin1234"


class Clock:
    """可推进的受控 UTC 时钟。"""

    def __init__(self, start: datetime = START) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> None:
        self.current = self.current + timedelta(seconds=seconds)


def _png_chunk(kind: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(kind + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def make_valid_png() -> bytes:
    """生成通过 ``album.media.valid_png`` 校验的最小 1x1 RGB PNG 字节流。"""
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xc2\x70\x3a")
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


MINIMAL_PNG = make_valid_png()


class FakeHTTPResponse:
    """模拟 ``urllib.request.urlopen`` 返回的上下文管理器响应。"""

    def __init__(self, payload: dict[str, Any] | str, status: int = 200) -> None:
        self.status = status
        raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        self._body = raw.encode("utf-8")

    def read(self, amt: int = -1) -> bytes:
        return self._body if amt < 0 else self._body[:amt]

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None


def openai_chat_payload(content: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


def extract_csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if not match:
        match = re.search(r'value="([^"]+)"\s+name="csrf_token"', html)
    assert match is not None, "未能从管理后台页面中提取 csrf_token"
    return match.group(1)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def login_user(client: FlaskClient, username: str, password: str = PASSWORD) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    token = resp.get_json()["data"]["token"]
    return bearer(token)


def login_admin(
    client: FlaskClient,
    username: str = "admin",
    password: str = ADMIN_PASSWORD,
) -> str:
    login_page = client.get("/admin/login")
    assert login_page.status_code == 200
    csrf = extract_csrf(login_page.get_data(as_text=True))
    resp = client.post(
        "/admin/login",
        data={"username": username, "password": password, "csrf_token": csrf},
        follow_redirects=True,
    )
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return extract_csrf(resp.get_data(as_text=True))


def upload_png(client: FlaskClient, headers: dict[str, str], filename: str = "campus.png") -> str:
    resp = client.post(
        "/api/uploads",
        headers=headers,
        data={"file": (io.BytesIO(MINIMAL_PNG), filename, "image/png")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 201, resp.get_data(as_text=True)
    return str(resp.get_json()["data"]["key"])


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def app(tmp_path: Path, clock: Clock) -> Iterator[Flask]:
    application = create_app({
        "INSTANCE_PATH": str(tmp_path / "instance"),
        "SECRET_KEY": "test-intelligence-signing-key",
        "NOW": clock,
        "PASSWORD_METHOD": "pbkdf2:sha256:1000",
        "SEED_ADMIN_PASSWORD": ADMIN_PASSWORD,
        "SEED_USER_PASSWORD": PASSWORD,
        "LLM_API_KEY": "",
        "LLM_BASE_URL": "https://example.invalid/v1",
        "LLM_MODEL": "test-chat-model",
        "LLM_VISION_MODEL": "test-vision-model",
        "LLM_TIMEOUT": 2.0,
        "TESTING": True,
    })
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture()
def client(app: Flask) -> FlaskClient:
    return app.test_client()


@pytest.fixture()
def make_user(app: Flask, clock: Clock) -> Callable[..., int]:
    def _make(
        username: str,
        password: str = PASSWORD,
        role: str = "user",
        status: str = "active",
    ) -> int:
        with app.app_context():
            user = User(
                username=username,
                password_hash=hash_password(password),
                role=role,
                status=status,
                created_at=clock().replace(tzinfo=None),
            )
            db.session.add(user)
            db.session.commit()
            return user.id

    return _make


@pytest.fixture()
def make_work(app: Flask, clock: Clock) -> Callable[..., int]:
    def _make(
        user_id: int,
        title: str,
        content: str = "校园活动精彩记录",
        tags: list[str] | None = None,
        activity_date: date | None = None,
        status: str = "visible",
        media_kind: str | None = None,
        created_at: datetime | None = None,
    ) -> int:
        with app.app_context():
            ts = (created_at or clock()).replace(tzinfo=None)
            act_date = activity_date or (ts + timedelta(hours=8)).date()
            work = Work(
                user_id=user_id,
                title=title,
                content=content,
                activity_date=act_date,
                status=status,
                created_at=ts,
                updated_at=ts,
            )
            db.session.add(work)
            db.session.flush()
            if tags:
                replace_tags(work, tags)
            if media_kind in ("image", "video"):
                ext = "png" if media_kind == "image" else "mp4"
                mime = "image/png" if media_kind == "image" else "video/mp4"
                key = f"{uuid.uuid4().hex}.{ext}"
                media_root = Path(app.config["MEDIA_ROOT"])
                payload = MINIMAL_PNG if media_kind == "image" else b"ftypisom-dummy-video"
                (media_root / key).write_bytes(payload)
                db.session.add(
                    Media(
                        work_id=work.id,
                        kind=media_kind,
                        file_key=key,
                        mime=mime,
                        size_bytes=len(payload),
                        position=0,
                        active=True,
                        created_at=ts,
                    )
                )
            db.session.commit()
            return work.id

    return _make


@pytest.fixture()
def make_interaction(app: Flask, clock: Clock) -> Callable[..., None]:
    def _make(
        work_id: int,
        user_id: int,
        *,
        score: int | None = None,
        comment: str | None = None,
        created_at: datetime | None = None,
    ) -> None:
        with app.app_context():
            ts = (created_at or clock()).replace(tzinfo=None)
            if score is not None:
                db.session.add(
                    Rating(
                        work_id=work_id,
                        user_id=user_id,
                        score=score,
                        created_at=ts,
                        updated_at=ts,
                    )
                )
            if comment is not None:
                db.session.add(
                    Comment(
                        work_id=work_id,
                        user_id=user_id,
                        content=comment,
                        created_at=ts,
                    )
                )
            db.session.commit()

    return _make
