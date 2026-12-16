# -*- coding: utf-8 -*-
from __future__ import annotations

import json

from app.agent import group_listen as gl
from app.agent import object_store as osstore


def test_build_object_key_prefix(monkeypatch):
    monkeypatch.setenv("MESH_QINIU_PREFIX", "Most/mesh-feishu/")
    key = osstore.build_object_key(
        chat_id="oc_abc",
        message_id="om_msg1",
        media_key="img_key_1",
        mtype="image",
        mime="image/png",
    )
    assert key.startswith("Most/mesh-feishu/oc_abc/om_msg1/")
    assert key.endswith(".png")


def test_upload_bytes_mocked(monkeypatch):
    monkeypatch.setenv("MESH_QINIU_ACCESS_KEY", "ak_test")
    monkeypatch.setenv("MESH_QINIU_SECRET_KEY", "sk_test")
    monkeypatch.setenv("MESH_QINIU_BUCKET", "frontier-1")
    monkeypatch.setenv("MESH_QINIU_DOMAIN", "https://frontier.geekpark.net")
    monkeypatch.setenv("MESH_QINIU_PREFIX", "Most/mesh-feishu/")
    monkeypatch.setenv("MESH_QINIU_UPLOAD_HOST", "https://up-z1.qiniup.com")

    class _Resp:
        status_code = 200
        content = b'{"key":"Most/mesh-feishu/x"}'

        def json(self):
            return {"key": "Most/mesh-feishu/x"}

    seen = {}

    def fake_request(method, url, **kwargs):
        seen["url"] = url
        return _Resp()

    monkeypatch.setattr(osstore.requests, "request", fake_request)
    url = osstore.upload_bytes(b"hello", key="Most/mesh-feishu/oc/om/a.jpg", mime="image/jpeg")
    assert url.startswith("https://frontier.geekpark.net/Most/mesh-feishu/")
    assert "up-z1.qiniup.com" in seen["url"]


def test_upload_resumable_for_video(monkeypatch):
    monkeypatch.setenv("MESH_QINIU_ACCESS_KEY", "ak_test")
    monkeypatch.setenv("MESH_QINIU_SECRET_KEY", "sk_test")
    monkeypatch.setenv("MESH_QINIU_BUCKET", "frontier-1")
    monkeypatch.setenv("MESH_QINIU_DOMAIN", "https://frontier.geekpark.net")
    monkeypatch.setenv("MESH_QINIU_BLOCK_SIZE", "8")
    monkeypatch.setenv("MESH_QINIU_UPLOAD_RETRIES", "2")

    calls: list[str] = []

    class _Resp:
        def __init__(self, payload):
            self.status_code = 200
            self.content = json.dumps(payload).encode()
            self._payload = payload

        def json(self):
            return self._payload

    def fake_request(method, url, **kwargs):
        calls.append(url)
        if "/mkblk/" in url:
            return _Resp({"ctx": f"ctx{len(calls)}", "host": "upload.qiniup.com"})
        if "/mkfile/" in url:
            return _Resp({"key": "Most/mesh-feishu/v.mp4"})
        return _Resp({"ok": True})

    monkeypatch.setattr(osstore.requests, "request", fake_request)
    data = b"abcdefghijklmnop"  # 16 bytes → 2 blocks of 8
    url = osstore.upload_bytes(
        data,
        key="Most/mesh-feishu/oc/om/v.mp4",
        mime="video/mp4",
    )
    assert url.endswith("/Most/mesh-feishu/oc/om/v.mp4")
    assert any("/mkblk/" in u for u in calls)
    assert any("/mkfile/" in u for u in calls)


def test_should_resumable_rules(monkeypatch):
    monkeypatch.setenv("MESH_QINIU_CHUNK_THRESHOLD", "100")
    assert osstore._should_resumable(b"x" * 50, "video/mp4") is True
    assert osstore._should_resumable(b"x" * 50, "image/png") is False
    assert osstore._should_resumable(b"x" * 150, "image/png") is True


def test_archive_message_media(monkeypatch, tmp_path):
    import sqlite3

    from app import db

    path = tmp_path / "arch.db"
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    c.execute(
        """CREATE TABLE feishu_group_msg_log(
          id INTEGER PRIMARY KEY, media_json TEXT, message_id TEXT)"""
    )
    c.execute(
        "INSERT INTO feishu_group_msg_log(id, media_json, message_id) VALUES (1,'[]','om_1')"
    )
    c.commit()

    monkeypatch.setenv("MESH_QINIU_ACCESS_KEY", "ak")
    monkeypatch.setenv("MESH_QINIU_SECRET_KEY", "sk")
    monkeypatch.setenv("MESH_QINIU_BUCKET", "frontier-1")
    monkeypatch.setenv("MESH_QINIU_DOMAIN", "https://frontier.geekpark.net")
    monkeypatch.setattr(
        gl.feishu_api,
        "download_message_resource",
        lambda mid, key, resource_type="image": (b"imgbytes", "image/jpeg"),
    )
    monkeypatch.setattr(
        osstore,
        "upload_bytes",
        lambda data, key="", mime="", force_resumable=False: (
            f"https://frontier.geekpark.net/{key}"
        ),
    )
    monkeypatch.setattr(db, "connect", lambda: c)

    out = gl.archive_message_media(
        log_id=1,
        message_id="om_1",
        chat_id="oc_1",
        media=[{"type": "image", "key": "img_abc"}],
    )
    assert out[0]["url"].startswith("https://frontier.geekpark.net/")
    c2 = sqlite3.connect(str(path))
    c2.row_factory = sqlite3.Row
    row = c2.execute("SELECT media_json FROM feishu_group_msg_log WHERE id=1").fetchone()
    saved = json.loads(row["media_json"])
    assert saved[0]["url"]
    c2.close()
